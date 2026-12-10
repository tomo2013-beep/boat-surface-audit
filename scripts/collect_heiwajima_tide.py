"""Collect the day’s tide reference from officially indexed Heiwajima racecards."""
from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from hashlib import sha256
import json
from pathlib import Path
import re
from subprocess import CalledProcessError, TimeoutExpired, run
from tempfile import TemporaryDirectory
from unicodedata import normalize

from collect_marugame_tide import JST
from collect_miyajima_tide import DAY, fetch

BASE = 'https://www.heiwajima.gr.jp'
SOURCE = BASE+'/s_pdf/s_pdf.htm'
PATH = re.compile(r'/pdf/heiwajima/bangumihyo/(20\d{6})\d{2}00\.pdf')
DATE = re.compile(r'(20\d\d)年(\d{1,2})月(\d{1,2})日\(([月火水木金土日])\)')
TIME = r'((?:[01]?\d|2[0-3]):[0-5]\d)'


def active_links(raw,today):
    html=raw.decode('utf-8')
    if not re.search(r'<title>\s*出走表PDF｜ボートレース平和島オフィシャルサイト\s*</title>',html):
        raise ValueError('unexpected Heiwajima index')
    blocks=re.split(r'<div\s+class=["\']s_pdf["\']\s*>',html)[1:]
    by_date={}
    for block in blocks:
        label=re.search(r'<h5>\s*([^<]+)\s*</h5>',block)
        paths=re.findall(r'<a\s+href=["\']([^"\']+)["\'][^>]*>\s*全ページ\s*</a>',block)
        if not label or len(paths)!=1:
            continue
        dm=DATE.fullmatch(normalize('NFKC',label[1].strip()))
        pm=PATH.fullmatch(paths[0])
        if not dm or not pm:
            continue
        day=datetime.strptime(pm[1],'%Y%m%d').date()
        y,m,d,weekday=dm.groups()
        if (int(y),int(m),int(d),weekday)!=(day.year,day.month,day.day,DAY[day.weekday()]):
            continue
        if -28 <= (day-today).days <= 1:
            by_date[day]=BASE+paths[0]
    return sorted(by_date.items(),reverse=True)[:3]


def parse_text(text,created,day):
    if created not in {day,day-timedelta(days=1)}:
        raise ValueError('document creation date does not match the racecard date')
    clean=normalize('NFKC',text)
    if 'BR‐heiwajima‐Free' not in clean and not re.search(r'BR[‐‑-]heiwajima[‐‑-]Free',clean):
        raise ValueError('Heiwajima cover marker missing')
    parts=re.findall(r'第1Rスタート展示\s*周\s*回\s*展\s*示[^\n]{0,48}\n\s*([大中小長若]潮)\s+満潮\s+時\s*刻\s+'+TIME+r'\s+潮\s*高\s+(\d{1,3})cm\s+干潮\s+時\s*刻\s+'+TIME+r'\s+潮\s*高\s+(\d{1,3})cm',clean)
    if len(parts)!=1:
        raise ValueError('tide block not unique')
    phase,high,hh,low,lh=parts[0]
    if high.zfill(5)==low.zfill(5) or not 0 <= int(lh) < int(hh) <= 500:
        raise ValueError('ambiguous tide time or height')
    return dict(measurement=False,tide_phase=phase,high_times_jst=[high.zfill(5)],low_times_jst=[low.zfill(5)],
                published_high_height_m=[int(hh)/100],published_low_height_m=[int(lh)/100])


def parse_pdf(raw,day):
    if not raw.startswith(b'%PDF-'):
        raise ValueError('not a PDF')
    with TemporaryDirectory() as tmp:
        p=Path(tmp)/'racecard.pdf'
        p.write_bytes(raw)
        meta=run(['pdfinfo','-isodates',str(p)],capture_output=True,check=True,timeout=6).stdout.decode('utf-8')
        m=re.search(r'^CreationDate:\s*(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:Z|[+-]\d\d(?::?\d\d)?))$',meta,re.M)
        if not m:
            raise ValueError('document creation date unavailable')
        created=datetime.fromisoformat(m[1]).astimezone(JST).date()
        text=run(['pdftotext','-f','1','-l','1','-raw','-enc','UTF-8',str(p),'-'],capture_output=True,check=True,timeout=8).stdout
    if not text or len(text)>256000:
        raise ValueError('unexpected cover text size')
    return parse_text(text.decode('utf-8'),created,day)


def collect(item):
    day,url=item
    try:
        data=fetch(url,12*1024*1024,21)
        row=parse_pdf(data,day)
        return str(day),dict(row,source_pdf_url=url,source_pdf_sha256=sha256(data).hexdigest())
    except Exception as e:
        print(f'::warning::Heiwajima {day} tide unavailable: {type(e).__name__}')
        return str(day),None


def main():
    cli=ArgumentParser()
    cli.add_argument('output',type=Path)
    opt=cli.parse_args()
    now=datetime.now(JST)
    try:
        index=fetch(SOURCE,1024*1024,12)
    except (CalledProcessError,TimeoutExpired):
        index=fetch(SOURCE,1024*1024,12)
    with ThreadPoolExecutor(max_workers=3) as pool:
        rows={d:r for d,r in pool.map(collect,active_links(index,now.date())) if r}
    out=dict(schema='boat-venue-tide-table/1.0',venue_code='04',source_url=SOURCE,
             fetched_at_jst=now.isoformat(timespec='seconds'),source_sha256=sha256(index).hexdigest(),
             kind='venue_published_tide_table_reference_only',dates=rows)
    opt.output.parent.mkdir(parents=True,exist_ok=True)
    temp=opt.output.with_suffix('.tmp')
    temp.write_text(json.dumps(out,ensure_ascii=False,separators=(',',':'))+'\n',encoding='utf-8')
    temp.replace(opt.output)
    print(f'Heiwajima: {len(rows)} dated indexed racecard tide rows')


if __name__=='__main__':
    main()
