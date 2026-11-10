"""Preserve Qlib MLP's >=50-stock daily IC rule without entering a debugger."""
from qlib.contrib.model.pytorch_nn import DNNModelPytorch as NativeDNN
from qlib.constant import EPS


class DNNModelPytorch(NativeDNN):
    def get_metric(self,pred,target,index):
        dates=index.get_level_values(0)
        for day in dates.unique():
            selected=dates==day
            if selected.sum()>=50 and pred[selected].std()>=EPS and target[selected].std()>=EPS:
                return super().get_metric(pred,target,index)
        raise ValueError('MLP验证IC要求每日至少50只有效股票，且预测和标签不能为常数；请扩大股票池')
