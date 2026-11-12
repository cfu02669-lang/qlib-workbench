"""Past-only Alpha158 windows in Qlib's feature-major [N,F,T] layout."""
import numpy as np
import pandas as pd


class Alpha158Sequence:
    def __init__(self,dataset,length=10,calendar=None):
        if isinstance(length,bool) or not isinstance(length,int) or not 2<=length<=60:
            raise ValueError('序列长度须为2至60')
        self.dataset=dataset;self.length=length
        self.segments=getattr(dataset,'segments',{})
        self.base=dataset.handler.fetch(col_set='feature',data_key='infer').sort_index()
        if self.base.shape[1]!=158:raise ValueError('序列适配要求恰好158个Alpha158特征')
        if not self.base.index.is_unique:raise ValueError('序列源索引重复')
        if calendar is None:
            from qlib.data import D
            dates=self.base.index.get_level_values('datetime')
            calendar=D.calendar(start_time=dates.min(),end_time=dates.max(),freq='day')
        self.calendar=pd.DatetimeIndex(calendar)

    def prepare(self,segments,col_set=('feature','label'),data_key='infer',**kwargs):
        if isinstance(segments,list):
            return [self.prepare(s,col_set=col_set,data_key=data_key,**kwargs) for s in segments]
        # Labels and sample membership retain exactly the original dataset's split.
        original=self.dataset.prepare(segments,col_set=['feature','label'],data_key=data_key,**kwargs)
        if col_set=='label':return original['label']
        idx=original.index;n=len(idx);width=158*self.length
        labels=original['label'];need_label=col_set!='feature'
        values=np.empty((n,width+(labels.shape[1] if need_label else 0)),dtype=np.float32)
        window=values[:,:width].reshape(n,158,self.length)
        dates=idx.get_level_values('datetime');stocks=idx.get_level_values('instrument')
        positions=self.calendar.get_indexer(dates)
        if (positions<0).any():raise ValueError('序列样本不在交易日历内')
        for lag in range(self.length):
            prior=positions-lag;valid=prior>=0
            lookup_dates=self.calendar[np.maximum(prior,0)]
            arrays={'datetime':lookup_dates,'instrument':stocks}
            lookup=pd.MultiIndex.from_arrays([arrays[name] for name in self.base.index.names],names=self.base.index.names)
            history=self.base.reindex(lookup).to_numpy(dtype=np.float32)
            if np.isinf(history).any():raise ValueError('序列特征包含无穷值')
            history=np.nan_to_num(history,nan=0.);history[~valid]=0.
            window[:,:,self.length-1-lag]=history
        features=[(str(name),f't-{lag}') for name in self.base.columns for lag in range(self.length-1,-1,-1)]
        if not need_label:
            return pd.DataFrame(values,index=idx,columns=pd.MultiIndex.from_tuples(features),copy=False)
        values[:,width:]=labels.to_numpy(dtype=np.float32)
        columns=pd.MultiIndex.from_tuples([('feature',f'{name}@{lag}') for name,lag in features]+[('label',str(c)) for c in labels.columns])
        return pd.DataFrame(values,index=idx,columns=columns,copy=False)
