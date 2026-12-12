"""Causal code-strategy interface. Python syntax is interpreted, never exec/eval.

Only numeric NumPy operations, JSON data and bounded control flow are exposed.
No files, networking, reflection, arbitrary imports or exchange client access.
"""
import ast
import hashlib
import json
import math
import operator
from pathlib import Path
import numpy as np

ROOT = Path(__file__).resolve().parent
TEMPLATES = ROOT/'strategies/binance'


def templates():
    return {'templates': [dict(id=n, title=t, code=(TEMPLATES/(n+'.py')).read_text(encoding='utf-8'))
                          for n,t in [('ai_grid','AI自适应网格 · 滚动岭回归'),('ma_cross','双均线 · 自由代码示例')]]}


def normalize_code(value):
    if 'strategy_code' not in value: return {}  # Historical jobs remain reproducible.
    code=value['strategy_code']
    if not isinstance(code,str) or not code.strip() or len(code.encode('utf-8'))>64000:
        raise ValueError('策略代码不能为空，且须小于64KB')
    Program(code)  # Static validation only, no strategy evaluation during submission.
    try: history=float(value.get('history_bars',256))
    except Exception: raise ValueError('历史窗口须为32至1000的整数') from None
    if isinstance(value.get('history_bars'),bool) or not math.isfinite(history) or history!=int(history) or not 32<=history<=1000:
        raise ValueError('历史窗口须为32至1000的整数')
    return {'strategy_code':code,'strategy_sha256':hashlib.sha256(code.encode('utf-8')).hexdigest(),'history_bars':int(history)}


def decision(value):
    if not isinstance(value,dict) or set(value)-{'target','reason','state','metrics'}:
        raise ValueError('策略返回须为含target/state/reason/metrics的字典')
    target=value.get('target')
    if target is not None and (isinstance(target,bool) or not isinstance(target,(float,int)) or not math.isfinite(target) or abs(target)>1):
        raise ValueError('target须为-1到1的有限数值或None')
    if not isinstance(value.get('state',{}),dict) or not isinstance(value.get('metrics',{}),dict):
        raise ValueError('策略state和metrics须为字典')
    if not isinstance(value.get('reason',''),str):raise ValueError('策略reason须为文字')
    try: text=json.dumps(value,allow_nan=False)
    except (ValueError,TypeError):raise ValueError('策略返回须能保存为JSON，不能含NaN或无穷大') from None
    if len(text.encode('utf-8'))>128000:raise ValueError('策略状态及返回值超过128KB')
    return {**value,'target':target,'state':value.get('state',{}),'metrics':value.get('metrics',{}),'reason':value.get('reason','')[:240]}


def context(bars,settings,**account):
    rows=[]
    for b in bars[-settings['history_bars']:]:
        row={'time':int(b[0]),'close_time':int(b[6])}
        row.update({k:float(np.float32(b[i])) for k,i in [('open',1),('high',2),('low',3),('close',4),('volume',5)]})
        rows.append(row)
    return {'symbol':settings['symbol'],'interval':settings['interval'],'bars':rows,**account}


class Function:
    def __init__(self,node,scope):self.node,self.scope=node,scope


class Return(Exception):
    def __init__(self,value):self.value=value


class Program:
    """Small allowlisted AST interpreter. User objects never become host callables."""
    NODES=(ast.Module,ast.Import,ast.alias,ast.FunctionDef,ast.arguments,ast.arg,ast.Return,ast.Assign,ast.AugAssign,
           ast.Expr,ast.If,ast.For,ast.Pass,ast.Name,ast.Constant,ast.List,ast.Tuple,ast.Dict,ast.Subscript,ast.Slice,
           ast.Attribute,ast.Call,ast.keyword,ast.BinOp,ast.UnaryOp,ast.BoolOp,ast.Compare,ast.IfExp,ast.ListComp,
           ast.comprehension,ast.Load,ast.Store,ast.Add,ast.Sub,ast.Mult,ast.Div,ast.FloorDiv,ast.Mod,ast.Pow,
           ast.MatMult,ast.USub,ast.UAdd,ast.Not,ast.And,ast.Or,ast.Eq,ast.NotEq,ast.Lt,ast.LtE,ast.Gt,ast.GtE,
           ast.Is,ast.IsNot,ast.In,ast.NotIn)
    OPS={ast.Add:operator.add,ast.Sub:operator.sub,ast.Mult:operator.mul,ast.Div:operator.truediv,
         ast.FloorDiv:operator.floordiv,ast.Mod:operator.mod,ast.Pow:operator.pow,ast.MatMult:operator.matmul}
    CMPS={ast.Eq:operator.eq,ast.NotEq:operator.ne,ast.Lt:operator.lt,ast.LtE:operator.le,ast.Gt:operator.gt,
          ast.GtE:operator.ge,ast.Is:operator.is_,ast.IsNot:operator.is_not,ast.In:lambda a,b:a in b,ast.NotIn:lambda a,b:a not in b}
    def __init__(self,code):
        try:self.tree=ast.parse(code)
        except SyntaxError as exc:raise ValueError('策略语法错误：'+str(exc)) from None
        if sum(1 for n in ast.walk(self.tree))>12000:raise ValueError('策略代码过于复杂')
        for node in ast.walk(self.tree):
            if not isinstance(node,self.NODES):raise ValueError('策略接口不支持语法：'+type(node).__name__)
            if isinstance(node,ast.Name) and node.id.startswith('_'):raise ValueError('策略不能使用私有名称')
            if isinstance(node,ast.Attribute) and node.attr.startswith('_'):raise ValueError('策略不能访问私有属性')
            if isinstance(node,ast.Import) and not (len(node.names)==1 and node.names[0].name=='numpy' and node.names[0].asname=='np'):
                raise ValueError('策略仅支持 import numpy as np')
            if isinstance(node,ast.FunctionDef) and (node.decorator_list or node.args.defaults or node.args.kw_defaults or node.args.vararg or node.args.kwarg or node.args.kwonlyargs):
                raise ValueError('策略函数不支持装饰器或可变参数')
        if not any(isinstance(n,ast.FunctionDef) and n.name=='on_bar' and len(n.args.args)==2 for n in self.tree.body):
            raise ValueError('策略须定义 on_bar(context, state) 函数')
        self.fuel=0;self.depth=0

    def tick(self):
        self.fuel-=1
        if self.fuel<0:raise ValueError('策略计算超过操作次数上限')

    def bounded(self,value):
        if isinstance(value,np.ndarray):
            if value.size>10000 or value.dtype.kind not in 'biuf':raise ValueError('只支持不超过10000元素的数值数组')
        elif isinstance(value,(list,tuple,dict,str)) and len(value)>10000:raise ValueError('策略容器过大')
        elif isinstance(value,(int,float,np.number)) and (not np.isfinite(value) or abs(value)>1e100):raise ValueError('策略数值无效或过大')
        return value

    def bind(self,node,value,scope):
        if isinstance(node,ast.Name):scope[node.id]=value
        elif isinstance(node,(ast.Tuple,ast.List)):
            if len(node.elts)!=len(value):raise ValueError('策略解包数量不匹配')
            for key,item in zip(node.elts,value):self.bind(key,item,scope)
        elif isinstance(node,ast.Subscript):
            obj=self.expr(node.value,scope);key=self.expr(node.slice,scope)
            if not isinstance(obj,(dict,list)):raise ValueError('仅可修改字典或列表')
            obj[key]=value;self.bounded(obj)
        else:raise ValueError('不支持该赋值目标')

    def block(self,nodes,scope):
        for n in nodes:
            self.tick()
            if isinstance(n,ast.Import):continue
            if isinstance(n,ast.FunctionDef):scope[n.name]=Function(n,scope)
            elif isinstance(n,ast.Assign):
                v=self.expr(n.value,scope)
                for target in n.targets:self.bind(target,v,scope)
            elif isinstance(n,ast.AugAssign):self.bind(n.target,self.binary(n.op,self.expr(n.target,scope),self.expr(n.value,scope)),scope)
            elif isinstance(n,ast.Return):raise Return(self.expr(n.value,scope) if n.value else None)
            elif isinstance(n,ast.If):self.block(n.body if self.expr(n.test,scope) else n.orelse,scope)
            elif isinstance(n,ast.For):
                items=self.expr(n.iter,scope)
                if not isinstance(items,(list,tuple,range,np.ndarray)) or len(items)>1000:raise ValueError('策略循环超过1000项或类型无效')
                for item in items:self.bind(n.target,item,scope);self.block(n.body,scope)
                self.block(n.orelse,scope)
            elif isinstance(n,ast.Expr):self.expr(n.value,scope)
            elif not isinstance(n,ast.Pass):raise ValueError('不支持该策略语句')

    def binary(self,op,a,b):
        if not all(isinstance(x,(int,float,np.number,np.ndarray)) for x in (a,b)):
            raise ValueError('算术仅允许数值和数值数组')
        if isinstance(op,ast.Pow) and (not isinstance(b,(int,float)) or abs(b)>16):raise ValueError('幂指数过大')
        if isinstance(op,ast.Mult):
            for seq,count in [(a,b),(b,a)]:
                if isinstance(seq,(str,list,tuple)) and isinstance(count,int) and len(seq)*max(count,0)>10000:raise ValueError('策略容器过大')
        if isinstance(a,np.ndarray) or isinstance(b,np.ndarray):
            if isinstance(op,ast.MatMult):
                if np.ndim(a)>2 or np.ndim(b)>2:raise ValueError('矩阵乘法仅支持一或二维数组')
                if np.ndim(a)==2 and np.ndim(b)==2 and a.shape[0]*b.shape[1]>10000:raise ValueError('矩阵输出过大')
            elif math.prod(np.broadcast_shapes(np.shape(a),np.shape(b)))>10000:raise ValueError('数组广播输出过大')
        return self.bounded(self.OPS[type(op)](a,b))

    def expr(self,n,scope):
        self.tick()
        if isinstance(n,ast.Constant):return self.bounded(n.value)
        if isinstance(n,ast.Name):
            if n.id not in scope:raise ValueError('策略名称未定义：'+n.id)
            return scope[n.id]
        if isinstance(n,(ast.List,ast.Tuple)):
            values=[self.expr(v,scope) for v in n.elts]
            return self.bounded(tuple(values) if isinstance(n,ast.Tuple) else values)
        if isinstance(n,ast.Dict):return self.bounded({self.expr(k,scope):self.expr(v,scope) for k,v in zip(n.keys,n.values)})
        if isinstance(n,ast.Subscript):
            obj=self.expr(n.value,scope)
            if not isinstance(obj,(dict,list,tuple,str,np.ndarray)):raise ValueError('策略下标对象无效')
            return obj[self.expr(n.slice,scope)]
        if isinstance(n,ast.Slice):return slice(*(self.expr(x,scope) if x else None for x in [n.lower,n.upper,n.step]))
        if isinstance(n,ast.BinOp):return self.binary(n.op,self.expr(n.left,scope),self.expr(n.right,scope))
        if isinstance(n,ast.UnaryOp):return self.bounded(({ast.USub:operator.neg,ast.UAdd:operator.pos,ast.Not:operator.not_}[type(n.op)])(self.expr(n.operand,scope)))
        if isinstance(n,ast.IfExp):return self.expr(n.body if self.expr(n.test,scope) else n.orelse,scope)
        if isinstance(n,ast.BoolOp):
            val=None
            for v in n.values:
                val=self.expr(v,scope)
                if isinstance(n.op,ast.And) and not val or isinstance(n.op,ast.Or) and val:return val
            return val
        if isinstance(n,ast.Compare):
            a=self.expr(n.left,scope)
            for op,right in zip(n.ops,n.comparators):
                b=self.expr(right,scope)
                if not self.CMPS[type(op)](a,b):return False
                a=b
            return True
        if isinstance(n,ast.ListComp):
            if len(n.generators)!=1 or n.generators[0].is_async:raise ValueError('仅支持单层列表推导')
            g=n.generators[0];items=self.expr(g.iter,scope);out=[];local=dict(scope)
            if not isinstance(items,(list,tuple,range,np.ndarray)) or len(items)>1000:raise ValueError('列表推导超过1000项')
            for item in items:
                self.bind(g.target,item,local)
                if all(self.expr(c,local) for c in g.ifs):out.append(self.expr(n.elt,local))
            return out
        if isinstance(n,ast.Call):
            args=[self.expr(v,scope) for v in n.args];kwargs={k.arg:self.expr(k.value,scope) for k in n.keywords}
            if None in kwargs:raise ValueError('不支持参数解包')
            return self.call(n.func,args,kwargs,scope)
        if isinstance(n,ast.Attribute):
            obj=self.expr(n.value,scope)
            if isinstance(obj,np.ndarray) and n.attr in ('T','shape'):return obj.T if n.attr=='T' else obj.shape
        raise ValueError('不支持该策略表达式：'+type(n).__name__)

    def call(self,node,args,kwargs,scope):
        if isinstance(node,ast.Name):
            name=node.id
            safe={'len':len,'float':float,'int':int,'bool':bool,'abs':abs,'min':min,'max':max,'round':round,'dict':dict,'list':list}
            if name=='range':
                r=range(*args)
                if len(r)>1000:raise ValueError('range超过1000项')
                return r
            if name in safe:return self.bounded(safe[name](*args,**kwargs))
            f=scope.get(name)
            if isinstance(f,Function):
                if kwargs or len(args)!=len(f.node.args.args):raise ValueError('策略函数参数不匹配')
                self.depth+=1
                if self.depth>10:raise ValueError('策略调用嵌套过深')
                local={**f.scope,**dict(zip((a.arg for a in f.node.args.args),args))}
                try:self.block(f.node.body,local)
                except Return as result:return result.value
                finally:self.depth-=1
                return None
        if isinstance(node,ast.Attribute):
            if isinstance(node.value,ast.Name) and node.value.id=='np':
                methods={'array':lambda a:np.asarray(a,dtype=float),'diff':np.diff,'log':np.log,'exp':np.exp,'sqrt':np.sqrt,
                         'mean':np.mean,'std':np.std,'maximum':np.maximum,'clip':np.clip,'rint':np.rint}
                if node.attr=='eye':
                    if len(args)!=1 or not isinstance(args[0],int) or not 1<=args[0]<=16:raise ValueError('eye维数须为1至16')
                    return np.eye(args[0])
                if node.attr=='array':
                    stack=[(args[0],0)];count=0
                    while stack:
                        value,depth=stack.pop();count+=1
                        if count>12000 or depth>8:raise ValueError('数组输入过大或嵌套过深')
                        if isinstance(value,(list,tuple)):stack.extend((x,depth+1) for x in value)
                        elif not isinstance(value,(int,float,np.number,np.ndarray)):raise ValueError('数组仅支持数值')
                if node.attr in ('maximum','clip'):
                    if math.prod(np.broadcast_shapes(*(np.shape(x) for x in args)))>10000:raise ValueError('数组广播输出过大')
                if node.attr=='diff' and (len(args)>1 and not 0<=args[1]<=8 or not 0<=kwargs.get('n',1)<=8):raise ValueError('差分阶数过大')
                if node.attr in methods:return self.bounded(methods[node.attr](*args,**kwargs))
            if (node.attr=='solve' and isinstance(node.value,ast.Attribute) and node.value.attr=='linalg'
                    and isinstance(node.value.value,ast.Name) and node.value.value.id=='np'):
                if kwargs or len(args)!=2 or np.shape(args[0])[0]>16:raise ValueError('线性求解最大16维')
                return self.bounded(np.linalg.solve(*args))
            obj=self.expr(node.value,scope)
            if isinstance(obj,dict) and node.attr=='get':return obj.get(*args,**kwargs)
            if isinstance(obj,np.ndarray) and node.attr in ('mean','std'):
                return self.bounded((np.mean if node.attr=='mean' else np.std)(obj,*args,**kwargs))
        raise ValueError('策略禁止调用该函数或属性')

    def run(self,ctx,state):
        self.fuel=200000;self.depth=0
        scope={}
        with np.errstate(all='raise'):
            self.block(self.tree.body,scope)
            return decision(self.call(ast.Name(id='on_bar'),[ctx,state],{},scope))


class CodeStrategy:
    def __init__(self,settings,folder):
        self.path=Path(folder)/'strategy.py';code=settings['strategy_code']
        if self.path.exists() and self.path.read_text(encoding='utf-8')!=code:raise ValueError('策略快照与任务代码不一致')
        self.path.write_text(code,encoding='utf-8');self.program=Program(code)
    def decide(self,ctx,state):
        # JSON copy prevents an unsuccessful evaluation from mutating durable state.
        return self.program.run(json.loads(json.dumps(ctx,allow_nan=False)),json.loads(json.dumps(state,allow_nan=False)))
