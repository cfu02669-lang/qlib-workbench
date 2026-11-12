import copy,unittest
from pathlib import Path
import numpy as np
import pandas as pd
import yaml
from ml_sequence import Alpha158Sequence


class SequenceTest(unittest.TestCase):
    def test_cache_contract_matches_qlib_expanded_dates_but_rejects_other_fit_dates(self):
        from ml_runner import dataset_contract
        value={'kwargs':{'handler':{'kwargs':{'fit_start_time':'2018-01-01','fit_end_time':'2019-12-27','infer_processors':[{'class':'RobustZScoreNorm','kwargs':{'fields_group':'feature'}}]}}}}
        expanded=copy.deepcopy(value);expanded['kwargs']['handler']['kwargs']['infer_processors'][0]['kwargs'].update(fit_start_time='2018-01-01',fit_end_time='2019-12-27')
        self.assertEqual(dataset_contract(value),dataset_contract(expanded))
        expanded['kwargs']['handler']['kwargs']['infer_processors'][0]['kwargs']['fit_end_time']='2021-12-31'
        self.assertNotEqual(dataset_contract(value),dataset_contract(expanded))

    def test_hist_new_stock_uses_unknown_relation_in_training_and_validation(self):
        import tempfile,json,torch
        from ml_pytorch_hist import HIST
        torch.set_num_threads(1)
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder);np.save(path/'matrix.npy',np.array([[0.,0.],[1.,0.],[0.,1.]],dtype=np.float32))
            (path/'index.json').write_text(json.dumps({'SH600000':1,'SZ000001':2}))
            model=HIST(d_feat=158,hidden_size=8,num_layers=1,GPU=-1,stock2concept=str(path/'matrix.npy'),stock_index=str(path/'index.json'),seed=42)
            index=pd.MultiIndex.from_product([pd.bdate_range('2020-01-02',periods=2),['SH600000','SH600036','SZ000001']],names=['datetime','instrument'])
            x=pd.DataFrame(np.random.default_rng(42).normal(size=(6,1580)).astype('float32'),index=index)
            y=pd.DataFrame(np.arange(6,dtype='float32')/10,index=index)
            ids=pd.Series([1.,np.nan,2.,1.,np.nan,2.],index=index)
            model.train_epoch(x,y,ids)
            loss,score=model.test_epoch(x,y,ids)
            self.assertTrue(np.isfinite([loss,score]).all())

    def test_windows_use_calendar_past_same_stock_and_keep_original_labels(self):
        days=pd.bdate_range('2020-01-02',periods=5)
        idx=pd.MultiIndex.from_product([days,['SH600000','SZ000001']],names=['datetime','instrument'])
        frame=pd.DataFrame(np.arange(10)[:,None]+np.arange(158)[None,:]*100,index=idx)
        # A missing stock-day must pad with zero rather than borrow the prior row.
        frame=frame.drop((days[1],'SH600000'))
        class Handler:
            def fetch(self,**kwargs):return frame
        class Dataset:
            handler=Handler()
            segments={'train':('2020-01-02','2020-01-08')}
            def prepare(self,*args,**kwargs):
                target=frame.loc[frame.index.get_level_values('datetime')>=days[2]]
                return pd.concat({'feature':target,'label':pd.DataFrame(9.,index=target.index,columns=['Y'])},axis=1)
        wrapper=Alpha158Sequence(Dataset(),3,days)
        self.assertEqual(wrapper.segments,Dataset.segments)
        out=wrapper.prepare('test')
        window=out['feature'].to_numpy().reshape(-1,158,3)
        np.testing.assert_array_equal(window[0,0],[0,0,4])
        np.testing.assert_array_equal(window[1,0],[1,3,5])
        np.testing.assert_array_equal(window[0,1],[100,0,104])
        self.assertTrue(out['label'].eq(9.).all().all())
        changed=frame.copy();changed.loc[(days[-1],slice(None)),:]=-999
        frame.loc[:,:]=changed
        again=Alpha158Sequence(Dataset(),3,days).prepare('test')
        np.testing.assert_array_equal(out.iloc[:2].to_numpy(),again.iloc[:2].to_numpy())

    def test_all_models_explicit_alpha158_preserve_default_360_and_validate(self):
        from ml_registry import default_config,compose,validate_model_config,MODELS,SEQUENCE_MODELS
        from ml_governance import validate_feature_contract
        base=yaml.safe_load((Path(__file__).parent/'workflow.yaml').read_text('utf-8'))
        for key in MODELS:
            original=default_config(base,key);cfg=copy.deepcopy(original);cfg['ml_feature_set']='Alpha158'
            if key in SEQUENCE_MODELS:cfg['ml_sequence_length']=10
            compose(cfg);validate_model_config(cfg);validate_feature_contract(cfg)
            self.assertEqual(cfg['task']['dataset']['kwargs']['handler']['class'],'Alpha158')
            self.assertEqual(original['task']['dataset']['kwargs']['handler']['class'],MODELS[key]['feature'])
            if key in SEQUENCE_MODELS:
                cfg['ml_sequence_length']=-1
                with self.assertRaises(ValueError):compose(cfg)

if __name__=='__main__':unittest.main()
