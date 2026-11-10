import os,sys,json
from pathlib import Path
ROOT=Path(__file__).resolve().parent
os.chdir(ROOT)
os.environ["MLFLOW_DISABLE_AGENT_HINT"]="1"
os.environ["MLFLOW_ALLOW_FILE_STORE"]="true"
os.environ["GIT_CONFIG_COUNT"]="1"
os.environ["GIT_CONFIG_KEY_0"]="safe.directory"
os.environ["GIT_CONFIG_VALUE_0"]=str(ROOT.parent)
import qlib
from qlib.data import D

def main():
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument("action",choices=["check","backtest"],default="check",nargs="?")
    args=parser.parse_args()
    import yaml
    from data_access import init_kwargs,source_status
    cfg=yaml.safe_load((ROOT/'workflow.yaml').read_text(encoding='utf-8'))
    provider=Path(cfg['qlib_init']['provider_uri']);provider=provider if provider.is_absolute() else ROOT/provider
    if not (provider/"calendars"/"day.txt").exists():
        raise SystemExit("Missing Qlib data: "+str(provider))
    if args.action=="backtest":
        from qlib.cli.run import workflow
        workflow(str(ROOT/"workflow.yaml"),experiment_name="local_alpha158_demo",uri_folder="mlruns")
    else:
        qlib.init(**init_kwargs(provider))
        cal=D.calendar(freq="day")
        stocks=D.list_instruments(D.instruments(cfg.get("market","all")),as_list=True)
        sample=D.features(stocks[:2],["$close","$volume"],start_time="2018-01-01",end_time="2018-01-10")
        assert not sample.empty and sample["$close"].notna().any()
        report={"qlib_version":qlib.__version__,"qlib_module":qlib.__file__,"provider":str(provider),"calendar_start":str(cal[0]),"calendar_end":str(cal[-1]),"instruments":len(stocks),"sample_rows":len(sample),"data_source":source_status(provider)}
        (ROOT/"initialization_report.json").write_text(json.dumps(report,indent=2),encoding="utf-8")
        print(json.dumps(report,indent=2))
if __name__=="__main__":main()

