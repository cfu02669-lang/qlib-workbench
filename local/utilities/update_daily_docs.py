from pathlib import Path
import re

root=Path.cwd()
note=('当前行情入口已切换为 data/cn_day_history 独立日线库。复权日线可用范围为 2009-01-05 至 2026-09-30。'
      '整合不复权日线可读取至 2026-10-20，新增日期的跨源复权因子仍待核验。'
      '1分钟和5分钟数据库及解压目录已停用，原始压缩包按年份保留，2026年另行归档。'
      '历史回测结果与代码快照保留。\n\n')
for name in ['使用说明.md','1分钟行情数据源说明.md','分钟回测使用说明.md']:
    p=root/name
    text=p.read_text(encoding='utf-8-sig')
    p.write_text(note+text,encoding='utf-8')
p=root/'web/app.js'
text=p.read_text(encoding='utf-8-sig')
text=re.sub(r"state\.workspace\+'[^']*1min'","state.workspace",text)
p.write_text(text,encoding='utf-8')

