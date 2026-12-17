"""Collect only numeric official tide-table data for Tokuyama, Kojima, Shimonoseki, Wakamatsu and Omura."""
from argparse import ArgumentParser
from datetime import date, datetime, timedelta
from hashlib import sha256
from html import unescape
from unicodedata import normalize
from pathlib import Path
from subprocess import run
import json
import re

from collect_marugame_tide import JST, TideTables, WEEK

SOURCES = {
    '18': 'https://www.boatrace-tokuyama.jp/modules/datafile/?page=index_tide_table',
    '19': 'https://www.boatrace-shimonoseki.jp/modules/datafile/?page=index_tide_table',
    '16': 'https://www.kojimaboat.jp/01shiomi/shiomi.htm',
    '20': 'https://www.wmb.jp/modules/datafile/?page=index_tide_table',
    '24': 'https://www.omurakyotei.jp/sio/',
}
PHASES = {'大潮', '中潮', '小潮', '長潮', '若潮'}
DAYS = '月火水木金土日'
EMPTY = {'-', '―', '－', '—', 'なし', ''}
FULL_DATE_TITLE = {'18': 'ボートレース徳山', '19': 'ボートレース下関', '20': 'ボートレース若松'}
FULL_DATE_HEADER = ['日付', '干潮', '満潮']
KOJI = ['日付', '日程', '満潮時刻', '干潮時刻', '潮周り']


def clocks(s):
    if s in EMPTY:
        return []
    out = []
    for t in re.split(r'[\s、・/,]+', s):
        if not re.fullmatch(r'(?:[01]?[0-9]|2[0-3]):[0-5][0-9]', t):
            raise ValueError('invalid tide time')
        out.append(t.zfill(5))
    if len(out) > 4 or len(set(out)) != len(out):
        raise ValueError('duplicate or excessive tide times')
    return sorted(out)


def event_height(s, times):
    if not times and s in EMPTY:
        return []
    if len(times) != 1 or not re.fullmatch(r'-?\d{1,2}(?:\.\d{1,2})?\s*m', s):
        raise ValueError('unexpected height or missing corresponding time')
    return [float(s[:-1])]


def parse_omura(html, anchor):
    # The event table has no year. Anchor to the source's date in both the
    # dated navigation and visible header, not to the requested race date.
    if '<title>ボートレース大村&gt; 今節の潮見</title>' not in html:
        raise ValueError('unexpected Omura official page')
    links = re.findall(r'href=["\x27]/yosou/point\.php\?day=(\d{8})["\x27]', html)
    # The current official page dates its navigation with the venue-24
    # race standings URL in its primary navigation (not the series submenu).
    standings = re.findall(
        r'<a\s+class=["\x27]ranking["\x27]\s+href=["\x27]https://www\.boatrace\.jp/owpc/pc/race/pointrank\?jcd=24(?:&amp;|&)hd=(\d{8})["\x27]', html)
    if set(links + standings) != {anchor.strftime('%Y%m%d')}:
        raise ValueError('Omura page date and JST fetch date disagree')
    today = re.findall(r'<p id="today">\s*(.*?)</p>', html, re.S)
    if len(today) != 1:
        raise ValueError('missing unique Omura date header')
    observed = normalize('NFKC', unescape(re.sub(r'<[^>]*>', '', today[0])))
    if re.sub(r'\s+', '', observed) != f'{anchor.month}/{anchor.day}({anchor.isoweekday()%7})':
        # The mobile/desktop source may zero-pad its month or day.
        m = re.fullmatch(r'(\d{1,2})/(\d{1,2})\((\d)\)', re.sub(r'\s+', '', observed))
        if not m or tuple(map(int, m.groups())) != (anchor.month, anchor.day, anchor.isoweekday()%7):
            raise ValueError('Omura visible date and JST fetch date disagree')

    groups = [t[1:] for t in TideTables(html).tables
              if t and [c[1] for c in t[0]] == ['', '', '干潮', '満潮', '潮']
              and all(c[0] == 'th' for c in t[0])]
    if len(groups) != 1 or not 1 <= len(groups[0]) <= 12:
        raise ValueError('missing or ambiguous Omura event tide table')
    window = [anchor+timedelta(days=n) for n in range(-12, 22)]
    rows, previous = {}, None
    for row in groups[0]:
        if len(row) != 5 or any(c[0] != 'td' for c in row):
            raise ValueError('unexpected Omura tide row')
        md, stage, low_text, high_text, phase = [normalize('NFKC', c[1]) for c in row]
        m = re.fullmatch(r'(\d{1,2})月(\d{1,2})日', md)
        if not m or not stage or phase not in PHASES:
            raise ValueError('invalid Omura event row')
        dates = [d for d in window if (d.month, d.day) == tuple(map(int,m.groups()))]
        if len(dates) != 1 or (previous and dates[0] != previous+timedelta(days=1)):
            raise ValueError('Omura event dates must form one current consecutive series')
        previous = dates[0]
        low, high = clocks(low_text), clocks(high_text)
        if set(high) & set(low):
            raise ValueError('ambiguous Omura tide times')
        if low or high:
            rows[previous.isoformat()] = dict(measurement=False, tide_phase=phase,
                                              high_times_jst=high, low_times_jst=low)
    if not rows or date.fromisoformat(max(rows)) < anchor:
        raise ValueError('no current Omura event tide data')
    return rows


def validate_kojima_today(html, anchor):
    # The schedule prints the month on the first day and at month changes.
    marker = r'<dt\b[^>]*class="[^"]*\btoday\b[^"]*"[^>]*>'
    markers = list(re.finditer(marker, html))
    if not markers:  # Idle days do not always identify "today".
        return
    error = 'Kojima page and fetch date disagree'
    if len(markers) != 1:
        raise ValueError(error)
    tail = r'\s*(?:(\d{1,2})/)?(\d{1,2})\s*</dt>\s*<dd[^>]*>\s*([月火水木金土日])\s*</dd>'
    today = re.search(marker + tail, html)
    if not today:
        raise ValueError(error)
    month, day, weekday = today.groups()
    if month is not None:
        if (int(month), int(day), weekday) != (anchor.month, anchor.day, DAYS[anchor.weekday()]):
            raise ValueError(error)
        return
    if (int(day), weekday) != (anchor.day, DAYS[anchor.weekday()]):
        raise ValueError(error)
    schedules = [m for m in re.finditer(r'<dl\b[^>]*class="[^"]*\bschedule\b[^"]*"[^>]*>(.*?)</dl>', html, re.S)
                 if m.start(1) <= today.start() and today.end() <= m.end(1)]
    if len(schedules) != 1:
        raise ValueError(error)
    # A short day may only inherit the previous explicit month within this
    # schedule, not from the clock or the tide table. Validate the whole prefix.
    prefix = html[schedules[0].start(1):today.start()]
    pair = re.compile(r'<dt\b[^>]*>' + tail)
    prior = list(pair.finditer(prefix))
    if not prior or pair.sub('', prefix).strip():
        raise ValueError(error)
    last = None
    for match in prior:
        m, d, w = match.groups()
        if m is None and last is None:
            raise ValueError(error)
        choices = []
        for year in (anchor.year-1, anchor.year, anchor.year+1) if m is not None else (last.year,):
            try:
                candidate = date(year, int(m) if m is not None else last.month, int(d))
            except ValueError:
                continue
            if 0 < (anchor-candidate).days <= 31 and DAYS[candidate.weekday()] == w and (last is None or candidate > last):
                choices.append(candidate)
        if len(choices) != 1:
            raise ValueError(error)
        last = choices[0]
    if (last.year, last.month) != (anchor.year, anchor.month):
        raise ValueError(error)


def parse(raw, code, anchor):
    html = raw.decode('utf-8')
    if code == '24':
        return parse_omura(html, anchor)
    if code in FULL_DATE_TITLE:
        if not re.search(r'<title>[^<]*' + re.escape(FULL_DATE_TITLE[code]) + r'[^<]*潮見表', html):
            raise ValueError('unexpected official full-date tide source')
    elif code == '16':
        if not re.search(r'<title>[^<]*潮汐表[^<]*ボートレース児島', html) or not re.search(
                r'<h6>\s*宇野港の満潮・干潮時刻を表示しています\s*</h6>', html):
            raise ValueError('unexpected Kojima source or reference port')
        validate_kojima_today(html, anchor)
    else:
        raise ValueError('unsupported venue')

    rows = {}
    for table in TideTables(html).tables:
        if not table or [x[1] for x in table[0]] != (FULL_DATE_HEADER if code in FULL_DATE_TITLE else KOJI):
            continue
        groups = table[1:]
        if code in FULL_DATE_TITLE:
            if not groups or [x[1] for x in groups[0]] != ['時刻', '潮位', '時刻', '潮位']:
                raise ValueError('unexpected full-date tide subheader')
            groups = groups[1:]
        for row in groups:
            if len(row) != 5 or any(x[0] != 'td' for x in row):
                raise ValueError('unexpected tide row')
            ds, one, two, three, four = [x[1] for x in row]
            record = {'measurement': False}
            if code in FULL_DATE_TITLE:
                m = re.fullmatch(r'(\d{4})/(\d{1,2})/(\d{1,2})', ds)
                if not m:
                    raise ValueError('expected explicit date')
                day = date(*map(int, m.groups()))
                if not -35 <= (day-anchor).days <= 125:
                    continue
                low, high = clocks(one), clocks(three)
                record.update(published_low_height_m=event_height(two, low),
                              published_high_height_m=event_height(four, high))
            else:
                m = re.fullmatch(r'(\d{1,2})/(\d{1,2})\s*([月火水木金土日])', ds)
                if not m or row[0][2] != WEEK[DAYS.index(m[3])]:
                    raise ValueError('inconsistent weekday')
                found = []
                for year in (anchor.year-1, anchor.year, anchor.year+1):
                    try:
                        d = date(year, int(m[1]), int(m[2]))
                    except ValueError:
                        continue
                    if -35 <= (d-anchor).days <= 125 and DAYS[d.weekday()] == m[3]:
                        found.append(d)
                if len(found) != 1:
                    raise ValueError('cannot assign year safely')
                day = found[0]
                high, low = clocks(two), clocks(three)
                if four not in PHASES:
                    raise ValueError('unknown tide phase')
                record['tide_phase'] = four
            if set(high) & set(low) or day.isoformat() in rows:
                raise ValueError('ambiguous event or duplicate date')
            if high or low:
                rows[day.isoformat()] = dict(record, high_times_jst=high, low_times_jst=low)
    if not rows or len(rows) > 132 or date.fromisoformat(max(rows)) < anchor:
        raise ValueError('no usable current table')
    return dict(sorted(rows.items()))


def main():
    ap = ArgumentParser()
    ap.add_argument('venue', choices=SOURCES)
    ap.add_argument('output', type=Path)
    arg = ap.parse_args()
    url = SOURCES[arg.venue]
    raw = run(['curl', '--fail', '--silent', '--show-error', '--proto', '=https',
               '--max-time', '18', '--retry', '1', '--retry-max-time', '25',
               '--max-filesize', str(1024*1024), url],
              capture_output=True, check=True, timeout=40).stdout
    if not raw or len(raw) > 1024*1024:
        raise ValueError('invalid official page size')
    fetched = datetime.now(JST)
    rows = parse(raw, arg.venue, fetched.date())
    data = dict(schema='boat-venue-tide-table/1.0', venue_code=arg.venue,
                source_url=url, fetched_at_jst=fetched.isoformat(timespec='seconds'),
                source_sha256=sha256(raw).hexdigest(),
                kind='venue_published_tide_table_reference_only', dates=rows)
    if arg.venue == '16':
        data.update(reference_location='宇野港', location_relation='other_named_port')
    arg.output.parent.mkdir(parents=True, exist_ok=True)
    tmp = arg.output.with_suffix('.tmp')
    tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(',', ':'))+'\n', encoding='utf-8')
    tmp.replace(arg.output)
    print(f'{arg.venue}: {len(rows)} dates; {min(rows)} to {max(rows)}')


if __name__ == '__main__':
    main()
