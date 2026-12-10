"""Publish numeric reference values only from the official Miyajima racecard cover."""
from argparse import ArgumentParser
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from hashlib import sha256
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from subprocess import run
from tempfile import TemporaryDirectory
from unicodedata import normalize

from collect_marugame_tide import JST

BASE = 'https://www.boatrace-miyajima.com'
SOURCE = BASE + '/racecard.html'
COVER = re.compile(re.escape(BASE) + r'/pdf/racelist/(\d{8})/color1\.pdf')
PHASES = {'大潮', '中潮', '小潮', '長潮', '若潮'}
DAY = '月火水木金土日'


class Links(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.result = set()
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        if tag != 'a':
            return
        attrs = dict(attrs)
        u = attrs.get('href') or ''
        if 'colorbt' in (attrs.get('class') or '').split() and COVER.fullmatch(u):
            self.result.add(u)


def published_cards(raw, anchor):
    html = raw.decode('utf-8')
    if not re.search(r'<title>\s*出走表\s*\|[^<]*ボートレース宮島\s*</title>', html):
        raise ValueError('unexpected official racecard index')
    cards = {}
    for url in Links(html).result:
        token = COVER.fullmatch(url)[1]
        day = datetime.strptime(token, '%Y%m%d').date()
        if day.strftime('%Y%m%d') != token:
            raise ValueError('invalid cover date')
        if -14 <= (day-anchor).days <= 2:
            cards[day] = url
    if len(cards) > 9:
        raise ValueError('unexpected number of recent racecards')
    # Limit bandwidth from the venue; covers are about 3MB each.
    return sorted(cards.items(), key=lambda item: (abs((item[0]-anchor).days), -item[0].toordinal()))[:5]


def parse_cover(text, expected):
    lines = [normalize('NFKC', s).replace('\u200b','') for s in text.splitlines()]
    if not any('出走表' in line for line in lines[:7]):
        raise ValueError('not a racecard front cover')
    ids = re.compile(r'令和\s*(\d{1,2})\s*年\s*(\d{1,2})\s*月\s*(\d{1,2})\s*日\s*\(([月火水木金土日])\)')
    anchors = [i for i in range(min(35,len(lines))) if '本日の' in lines[i] and '満潮' in lines[i]]
    if len(anchors) != 1:
        raise ValueError('today’s tide block not uniquely identified')
    i = anchors[0]
    region = '\n'.join(lines[max(0,i-3):i+6])
    dates = set(ids.findall(region))
    if len(dates) != 1 or not re.search(r'主\s*催\s*宮島ボートレース企業団', region):
        raise ValueError('cover date or issuer unconfirmed')
    era,month,day,weekday = dates.pop()
    if date(2018+int(era), int(month), int(day)) != expected or DAY[expected.weekday()] != weekday:
        raise ValueError('cover and link date differ')
    phase = re.findall(r'潮[ \t]*位[ \t]*([大中小長若]潮)',region)
    if len(phase) != 1 or phase[0] not in PHASES:
        raise ValueError('tide block anchor missing')
    result = {'measurement':False,'tide_phase':phase[0]}
    for label,key in [('満潮','high'),('干潮','low')]:
        if region.count(label) != 1:
            raise ValueError('duplicate or missing tide label')
        hits = re.findall(label+r'[ \t]+([01]?\d|2[0-3]):([0-5]\d)[ \t]+(-?\d{1,2}(?:\.\d{1,2})?)[ \t]*m\b',region)
        if len(hits) != 1:
            raise ValueError('ambiguous tide time or height')
        hour,minute,height = hits[0]
        result[key+'_times_jst'] = [f'{int(hour):02}:{minute}']
        result['published_'+key+'_height_m'] = [float(height)]
    if result['high_times_jst'] == result['low_times_jst']:
        raise ValueError('high and low share one time')
    return result


def fetch(url, limit, seconds):
    r = run(['curl','--fail','--silent','--show-error','--proto','=https',
             '--max-time',str(seconds),'--max-filesize',str(limit),url],
            capture_output=True,check=True,timeout=seconds+4)
    if not 0 < len(r.stdout) <= limit:
        raise ValueError('unexpected download length')
    return r.stdout


def from_pdf(raw, day):
    if not raw.startswith(b'%PDF-'):
        raise ValueError('cover response is not a PDF')
    with TemporaryDirectory() as tmp:
        file = Path(tmp)/'cover.pdf'
        file.write_bytes(raw)
        text = run(['pdftotext','-f','1','-l','1','-layout','-enc','UTF-8',str(file),'-'],
                   check=True,capture_output=True,timeout=9).stdout
    if not text or len(text)>200000:
        raise ValueError('front page text unavailable')
    return parse_cover(text.decode('utf-8'),day)


def collect(item):
    day,url=item
    try:
        raw=fetch(url,8*1024*1024,24)
        row=from_pdf(raw,day)
        row.update(source_pdf_url=url,source_pdf_sha256=sha256(raw).hexdigest())
        return str(day),row
    except Exception as e:
        # One bad or not-yet-readable cover must not affect other dates.
        print(f'::warning::Miyajima {day} tide unavailable: {type(e).__name__}')
        return str(day),None


def main():
    args = ArgumentParser()
    args.add_argument('output',type=Path)
    opt=args.parse_args()
    raw=fetch(SOURCE,1024*1024,14)
    fetched=datetime.now(JST)
    with ThreadPoolExecutor(max_workers=3) as executor:
        rows={k:v for k,v in executor.map(collect,published_cards(raw,fetched.date())) if v}
    result=dict(schema='boat-venue-tide-table/1.0',venue_code='17',source_url=SOURCE,
                fetched_at_jst=fetched.isoformat(timespec='seconds'),source_sha256=sha256(raw).hexdigest(),
                kind='venue_published_tide_table_reference_only',dates=rows)
    opt.output.parent.mkdir(parents=True,exist_ok=True)
    tmp=opt.output.with_suffix('.tmp')
    tmp.write_text(json.dumps(result,ensure_ascii=False,separators=(',',':'))+'\n',encoding='utf-8')
    tmp.replace(opt.output)
    print(f'Miyajima: {len(rows)} official cover dates (currently listed only)')


if __name__ == '__main__':
    main()
