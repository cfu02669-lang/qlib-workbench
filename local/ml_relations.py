"""Freeze HIST relations before training. No executable/pickled external metadata."""
from pathlib import Path
import hashlib
import json
import numpy as np
import pandas as pd
from storage import atomic_json

ROOT=Path(__file__).resolve().parent


def prepare_relations(config,directory):
    relation=config.get('hist_relation',{'source':'bigquant','path':''})
    cutoff=pd.Timestamp(config['task']['dataset']['kwargs']['segments']['train'][0])-pd.Timedelta(days=1)
    if relation.get('source')=='csv':
        path=Path(relation.get('path','')).resolve()
        if not path.is_relative_to(ROOT.parents[1]):raise ValueError('关系CSV须位于本工作区')
        frame=pd.read_csv(path,dtype=str)
        if not {'date','instrument','concept'}<=set(frame):raise ValueError('关系CSV需要date、instrument、concept列')
        frame['date']=pd.to_datetime(frame.date,errors='raise')
        frame=frame.loc[frame.date<=cutoff]
        source={'path':str(path),'sha256':hashlib.sha256(path.read_bytes()).hexdigest()}
    elif relation.get('source')=='bigquant':
        from data_access import read_bigquant_table
        from subdatabases import database
        frame=read_bigquant_table('cn_stock_industry_component',columns=['date','instrument','industry','industry_level1_code'],start=(cutoff-pd.Timedelta(days=45)).date().isoformat(),
            end=cutoff.date().isoformat(),provider=database('bigquant')['provider'])
        if frame.empty:raise ValueError('训练开始前没有行业快照，请调整日期或提供关系CSV')
        frame=frame.loc[frame.industry.eq('sw2014')].copy()
        frame['concept']=frame.industry_level1_code
        frame['date']=pd.to_datetime(frame.date)
        source={'table':'cn_stock_industry_component','classification':'sw2014 level1','publication_vintage_verified':False}
    else:raise ValueError('未知HIST关系来源')
    if frame.empty:raise ValueError('训练开始前没有可用关系，不能使用未来快照')
    day=frame.date.max();frame=frame.loc[frame.date.eq(day)].dropna(subset=['instrument','concept'])
    frame['instrument']=frame.instrument.map(lambda x:x.split('.')[1]+x.split('.')[0] if '.' in x else x).str.upper()
    if not frame.instrument.str.fullmatch('(SH|SZ|BJ)[0-9]{6}').all():raise ValueError('关系表证券代码格式无效')
    instruments=sorted(frame.instrument.unique());concepts=sorted(frame.concept.unique())
    if not concepts or not instruments:raise ValueError('关系矩阵为空')
    # Row zero is explicitly unknown, not a guessed relation for future listings.
    indices={s:i+1 for i,s in enumerate(instruments)};cols={s:i for i,s in enumerate(concepts)}
    matrix=np.zeros((len(indices)+1,len(cols)),dtype=np.float32)
    for row in frame.itertuples():matrix[indices[row.instrument],cols[row.concept]]=1.
    directory=Path(directory);directory.mkdir(parents=True,exist_ok=True)
    np.save(directory/'stock2concept.npy',matrix,allow_pickle=False)
    atomic_json(directory/'stock_index.json',indices)
    manifest={'snapshot_date':day.date().isoformat(),'cutoff':cutoff.date().isoformat(),'source':source,
              'stocks':len(indices),'concepts':len(cols),'unknown_row':0,'formal_pit_certified':False}
    atomic_json(directory/'relations.json',manifest)
    return {'matrix':str(directory/'stock2concept.npy'),'index':str(directory/'stock_index.json'),'manifest':manifest}
