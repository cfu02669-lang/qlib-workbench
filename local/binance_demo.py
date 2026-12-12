"""Trading transport pinned to Binance USD-M Demo. No live trading routes."""
import hashlib
import hmac
import json
from urllib import request, error, parse

import binance_gateway as gateway


class DemoError(ValueError):
    def __init__(self, message, code=None, ambiguous=False):
        super().__init__(message)
        self.code, self.ambiguous = code, ambiguous


class DemoTradingClient(gateway.Client):
    HOST = 'https://demo-fapi.binance.com'
    READ = {'/fapi/v1/order','/fapi/v1/openOrders','/fapi/v1/userTrades',
            '/fapi/v1/income','/fapi/v1/positionSide/dual','/fapi/v1/multiAssetsMargin'}
    WRITE = {('POST','/fapi/v1/order'),('POST','/fapi/v1/leverage'),
             ('POST','/fapi/v1/marginType'),('DELETE','/fapi/v1/order')}

    def __init__(self):
        super().__init__({'environment':'demo','market':'usdm'})
        self.assert_demo()

    def assert_demo(self):
        if self.env != 'demo' or self.market != 'usdm' or self.base != self.HOST:
            raise DemoError('在线执行仅允许U本位模拟盘')
        if not self.item.get('credentials') or self.item.get('key_origin') != 'demo':
            raise DemoError('请在币安连接的“模拟盘/U本位”重新保存Demo Trading专用密钥，并确认密钥来源')
        with gateway.LOCK:
            _, _, current = gateway._settings({'environment':'demo','market':'usdm'})
        if current.get('credentials') != self.item.get('credentials'):
            raise DemoError('本机密钥已更改或移除，请停止任务并重新核对连接')

    def get(self, path, params=None, signed=False):
        self.assert_demo()
        if signed and path in self.READ:
            return self.auth('GET',path,params)
        return super().get(path,params,signed)

    def auth(self, method, path, params=None):
        self.assert_demo()
        if not ((method=='GET' and path in self.READ) or (method,path) in self.WRITE):
            raise DemoError('未登记的模拟盘操作')
        args = dict(params or {})
        if method in ('POST','DELETE'):
            symbol = args.get('symbol','')
            if not isinstance(symbol,str) or not symbol.endswith('USDT') or not symbol.isalnum():
                raise DemoError('只支持USDT合约')
        if path=='/fapi/v1/order' and method=='POST':
            if args.get('type')!='MARKET' or args.get('side') not in ('BUY','SELL'):
                raise DemoError('在线首版仅允许市价单')
            if not str(args.get('newClientOrderId','')).startswith('qon'):
                raise DemoError('订单必须带本任务编号')
        if path=='/fapi/v1/order' and method=='DELETE':
            if not str(args.get('origClientOrderId','')).startswith('qon'):
                raise DemoError('仅允许撤销本任务订单')
        if path=='/fapi/v1/marginType' and args.get('marginType')!='ISOLATED':
            raise DemoError('在线首版仅支持逐仓')
        if path=='/fapi/v1/leverage' and not 1<=int(args.get('leverage',0))<=5:
            raise DemoError('在线模拟杠杆范围为1至5倍')
        try:
            keys=json.loads(gateway.crypt(bytes.fromhex(self.item['credentials']),decrypt=True))
        except Exception:
            raise DemoError('模拟盘密钥无法解密，请重新保存') from None
        clock=super().get('/fapi/v1/time')
        args.update(timestamp=int(clock['serverTime']),recvWindow=5000)
        query=parse.urlencode(args)
        query+='&signature='+hmac.new(keys['secret'].encode(),query.encode(),hashlib.sha256).hexdigest()
        headers={'X-MBX-APIKEY':keys['key'],'User-Agent':'Qlib-Demo-Online/1.0'}
        url=self.HOST+path
        if method=='GET':url+='?'+query;body=None
        else:body=query.encode();headers['Content-Type']='application/x-www-form-urlencoded'
        req=request.Request(url,data=body,headers=headers,method=method)
        try:
            with self.opener.open(req,timeout=15) as response:
                value=json.loads(response.read(4000000))
                if isinstance(value,dict) and isinstance(value.get('code'),int) and value['code']<0:
                    raise DemoError('模拟盘拒绝请求',value['code'],ambiguous=value['code'] in (-1006,-1007))
                return value
        except error.HTTPError as exc:
            code=None
            try:code=json.loads(exc.read(65536)).get('code')
            except Exception:pass
            if not isinstance(code,int):code=None
            text=gateway.ERRORS.get(code,'模拟盘请求失败，请核对账户权限、网络和交易规则')
            unknown=exc.code>=500 or code in (-1006,-1007)
            raise DemoError(f'HTTP {exc.code}'+(f' / {code}' if code is not None else '')+'：'+text,
                            code,ambiguous=unknown) from None
        except DemoError:raise
        except (error.URLError,TimeoutError,OSError,ValueError):
            raise DemoError('模拟盘响应未知，请按订单编号查询；程序不会自动重发订单',ambiguous=True) from None
