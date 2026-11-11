"""Run-scoped in-memory annual partitions, preserving DailyFeatureProvider formulas."""
from pathlib import Path
import pandas as pd
from daily_source import DailyFeatureProvider
from data_access import source_status

_CONTEXT=None

class MarketFeatureProvider(DailyFeatureProvider):
    cache_size=50000
    def _read_parts(self,manifest,code,first,last):
        if _CONTEXT is None:raise ValueError('全市场行情缓存尚未初始化')
        if Path(manifest['source_root']).resolve()!=_CONTEXT['source_root']:raise ValueError('全市场缓存与当前数据库不匹配')
        pieces=[]
        for year in range(first,last+1):
            if year not in _CONTEXT['years']:
                part=manifest['partitions'].get(str(year))
                if not part:continue
                path=Path(part['path'])
                stat=path.stat()
                if (stat.st_size,stat.st_mtime_ns)!=(part['size'],part['mtime_ns']):raise ValueError('全市场源分区已变化')
                if manifest.get('bigquant_reference'):
                    from data_safety import verify_registered_file
                    verify_registered_file(path,_CONTEXT['provider'])
                print('缓存全市场日线分区',year,flush=True)
                frame=pd.read_parquet(path)
                frame=frame.loc[frame.source.isin(manifest.get('price_sources',['existing']))]
                frame=frame.loc[frame.code.isin(_CONTEXT['raw_codes'])]
                groups=frame.groupby('code',sort=False).indices
                _CONTEXT['years'][year]=(frame,groups)
            frame,groups=_CONTEXT['years'][year]
            indices=groups.get(code[2:])
            if indices is not None:pieces.append(frame.iloc[indices])
        return pieces

def prepare_market_data(provider,codes):
    global _CONTEXT
    source=source_status(provider)
    if source.get('feature_provider',{}).get('class')!='DailyFeatureProvider':raise ValueError('全市场模式需要已接入的独立日线库')
    _CONTEXT={'provider':str(Path(provider).resolve()),'source_root':Path(source['source_root']).resolve(),
              'raw_codes':{c[2:] for c in codes},'years':{}}
    return {'class':'MarketFeatureProvider','module_path':'market_data'}
