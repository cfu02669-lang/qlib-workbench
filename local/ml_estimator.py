"""Qlib Model adapter; preserves native learning algorithms and model-specific fit options."""
from importlib import import_module
import inspect
import numpy as np
from qlib.model.base import Model
from ml_registry import MODELS, parameters


def plateau_scheduler(optimizer):
    # Qlib 0.9.7 compares version strings lexically (2.15 < 2.6). Use the
    # unchanged scheduler settings directly, without the removed verbose flag.
    import torch
    return torch.optim.lr_scheduler.ReduceLROnPlateau(optimizer,mode='min',factor=.5,
        patience=10,threshold=.0001,threshold_mode='rel',cooldown=0,min_lr=.00001,eps=1e-8)


class WorkbenchModel(Model):
    def __init__(self,model_id='lightgbm',params=None,relation_files=None,feature_set=None,sequence_length=None):
        self.model_id=model_id;self.params=parameters(model_id,params)
        self.relation_files=relation_files;self.estimator=None
        self.feature_set=feature_set or MODELS[model_id]['feature'];self.sequence_length=sequence_length

    def _dataset(self,dataset):
        if self.sequence_length is None:return dataset
        from ml_sequence import Alpha158Sequence
        return Alpha158Sequence(dataset,self.sequence_length)

    def fit(self,dataset,reweighter=None):
        p=dict(self.params);kind=self.model_id;entry=MODELS[kind];fit={}
        if kind in ('ols','ridge','lasso'):
            options={'estimator':kind,'alpha':p.get('alpha',0.),'fit_intercept':True,'include_valid':False}
        elif kind in ('lightgbm','xgboost','catboost'):
            rounds=p.pop('num_boost_round');early=p.pop('early_stopping_rounds');threads=p.pop('num_threads');seed=p.pop('seed')
            if kind=='lightgbm':
                options={**p,'num_threads':threads,'seed':seed,'loss':'mse'}
            elif kind=='xgboost':
                options={**p,'nthread':threads,'seed':seed,'objective':'reg:squarederror','tree_method':'hist','device':'cpu'}
            else:
                options={'loss':'RMSE','learning_rate':p['learning_rate'],'depth':p['max_depth'],'thread_count':threads,'random_seed':seed,'allow_writing_files':False}
            fit={'num_boost_round':rounds,'early_stopping_rounds':early,'verbose_eval':False}
        elif kind=='ensemble':
            options={**p,'base_model':'gbm','loss':'mse','verbosity':-1,'sub_weights':[1.]*p['num_models'],
                     'sample_ratios':[.8,.7,.6,.5,.4]}
        elif kind=='mlp':
            hidden=p.pop('hidden_size');options={**p,'GPU':-1,'optimizer':'adam','loss':'mse',
                'pt_model_kwargs':{'input_dim':158,'layers':(hidden,)},'scheduler':plateau_scheduler}
        else:
            options={**p,'d_feat':158 if self.feature_set=='Alpha158' else 6,'GPU':-1,'loss':'mse','metric':'loss'}
            if kind=='transformer':options['n_jobs']=0
            if kind=='hist':
                if not self.relation_files:raise ValueError('HIST需要先准备训练前关系快照')
                options.update(stock2concept=self.relation_files['matrix'],stock_index=self.relation_files['index'],model_path=None,base_model='GRU')
            if kind=='gats':options.update(model_path=None,base_model='GRU')
        module='ml_'+entry['module'] if kind in ('gats','hist','catboost') else 'qlib.contrib.model.'+entry['module']
        if kind=='mlp':module='ml_dnn'
        if entry['dependency']=='torch':
            import torch
            import os
            torch.set_num_threads(int(os.environ.get('QLIB_WORKBENCH_THREADS','4')))
            if os.environ.get('QLIB_WORKBENCH_DEVICE')=='cuda':
                if not torch.cuda.is_available():raise RuntimeError('CUDA was requested but is not available to the worker')
                options['GPU']=0
        self.estimator=getattr(import_module(module),entry['cls'])(**options)
        accepted=inspect.signature(self.estimator.fit).parameters
        if reweighter is not None and 'reweighter' in accepted:fit['reweighter']=reweighter
        self.estimator.fit(self._dataset(dataset),**fit)

    def predict(self,dataset,segment='test'):
        if self.estimator is None:raise ValueError('模型尚未训练')
        result=self.estimator.predict(self._dataset(dataset),segment=segment)
        if not result.index.is_unique or not np.isfinite(result.to_numpy()).all():raise ValueError('预测结果存在重复索引或非有限分数')
        return result

    def get_feature_importance(self,*args,**kwargs):
        method=getattr(self.estimator,'get_feature_importance',None)
        if method is None:raise NotImplementedError('该模型不提供树模型特征重要性')
        return method(*args,**kwargs)
