"""Local source documents, immutable editions, and evidence-based batch checks."""
import io
import json
import re
import unicodedata
import zipfile
from collections import defaultdict
from datetime import date
from decimal import Decimal
from pathlib import Path

from backend.storage.store import _now


TOKEN = re.compile(r'\{\{([^\W\d]\w{0,31})\}\}')
MAX_FILE = 20 * 1024 * 1024
MAX_WORD_XML = 8 * 1024 * 1024
MAX_BODY = 60_000
MISSING = '【待补原文：'
_PURPOSES = ('product', 'notice')
_W = '{http://schemas.openxmlformats.org/wordprocessingml/2006/main}'
_NOTICE = re.compile(r'预约(?:提醒|通知|时间|地点)|您(?:的预约|已?预约了)|到店提醒|取件(?:提醒|通知)|会议通知|办理通知|停(?:水|电|业)通知|请(?:于|在规定时间).{0,40}(?:到场|办理|报到|签到|领取)|本次(?:提醒|通知)')
_PROMOTION = re.compile(r'促销|优惠购买|限时(?:优惠|特惠)|新品(?:推荐|促销|优惠)|立即(?:下单|购买)|欢迎选购|购买.{0,12}(?:享受|立减|赠送)|推荐.{0,12}(?:新品|商品|产品|购买)')
_PRICE = re.compile(r'(?:[¥￥$]\s*\d|\d(?:[\d,.]*\d)?\s*(?:元|块钱|美元|人民币))')
_TABLE_REF = re.compile(r'(?:价(?:格)?|报价|优惠|收费|费用|折扣).{0,16}(?:见|参照|参考|详列于|如下).{0,8}(?:表|附件)|(?:见|参照|参考).{0,8}(?:价格表|报价表|收费表)')
_PLACE = re.compile(r'(?:以下|下列|如下)(?:的)?(?:地址|地点)|(?:地址|地点)(?:如下|见下|[：:])')
_BLANK = re.compile(r'^(?:未定|待定|待补(?:充)?|待填写|待确认|另行通知|详见附件|见下文|TBD|XXX|[-—_…]+)[。.!！]?$|^$',
                    re.IGNORECASE)
_PLACE_WORD = re.compile(r'[\w\u3400-\u9fff]{1,}(?:市|区|县|镇|村|路|街|巷|栋|座|号|层|楼|室|厅|园|馆|场|中心|门店|医院|公司|大厦|酒店|公园|校区|地铁站|服务站|会议室|店)|\{\{[^{}]+\}\}')
_AMOUNT_LABEL = re.compile(r'(非会员价|普通价|标准价|零售价|会员价|优惠价|活动价|原价|售价|价格|费用|单价)\s*(?:为|是|为人民币)?\s*[:：]?\s*([¥￥$]?)\s*(\d+(?:\.\d+)?)\s*(美元|元|人民币)?')
_DATE = r'(?:(?P<year>\d{4})[年/-])?(?P<month>\d{1,2})(?P<sep>[月/-])(?P<day>\d{1,2})(?P<unit>日|号)?'
_DATE_RE = re.compile(r'(?<!\d)' + _DATE + r'(?!\d)')
_DATE_LABEL = re.compile(r'((?:活动|报名|预约|会议|办理|通知|优惠|服务|到店|签到|报到)(?:开始|结束|截止)?(?:时间|日期)|(?:生效|截止|开始|结束)(?:日期|时间)?)\s*(?:为|是)?\s*[:：]?\s*$')
_FIELD_LABEL = re.compile(r'^(?:活动|预约|营业|报名|联系)?(?:时间|日期|请|须知|说明|价格|费用|电话|事项|流程|方式|注意|条件|产品|详情|截至|通知)')
_MISSING_VALUE = re.compile(r'(?:标准价|会员价|优惠价|售价|预约时间|活动日期|有效期|截止时间)\s*[:：]\s*(?:待补(?:充)?|待填写|TBD|XXX|[—_…]+)?(?:[。；]|$)', re.I)
_PRICE_COL = re.compile(r'价(?:格|目)?|收费|金额|费用')


def _text(value, field, limit):
    if not isinstance(value, str):
        raise ValueError(f'{field}应为文字。')
    value = value.replace('\r\n', '\n').replace('\r', '\n').strip()
    if len(value) > limit or re.search(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]', value):
        raise ValueError(f'{field}含不可读字符或超过 {limit} 字，请核对原文。')
    return value


def article_fields(body):
    """List placeholder names in first-use order. Malformed tokens surface in preflight."""
    if '｛' in body or '｝' in body:
        raise ValueError('客户字段请使用半角花括号，例如 {{预约时间}}。')
    return list(dict.fromkeys(TOKEN.findall(body)))


def suggest_purpose(body):
    if _NOTICE.search(body):
        return 'notice'
    if _PROMOTION.search(body):
        return 'product'
    return 'notice' if re.search(r'通知|提醒|预约|告知|报到|取件|签到', body) else 'product'


def _slice(lines, start, count):
    return [s.strip() for s in lines[start:start+count] if s.strip()]


def _has_address(line, following, marker):
    tail = line[marker.end():].strip(' ：:，,。.')
    if _PLACE_WORD.search(tail):
        return True
    # An explicit label permits an ordinary place name such as “天安门” or “The Bund”.
    candidates = [tail] if tail else []
    candidates.extend(_slice(following, 0, 3)[:1])
    return any(_PLACE_WORD.search(s) or (not _BLANK.fullmatch(s) and not _FIELD_LABEL.match(s)
               and len(s) >= 2 and not re.match(r'参加|集合|办理|签到|报到|领取|前往|进行', s))
               for s in candidates)


def _date_parts(match):
    year = match['year']
    month, day = int(match['month']), int(match['day'])
    date(int(year) if year else 2000, month, day)
    return (int(year) if year else None, month, day)


def _earlier(end, start):
    if (start[0] is None) != (end[0] is None):
        return False
    if start[0] is None and start[1] == 12 and end[1] == 1:
        return False  # A cross-year holiday period is valid.
    return end < start


def _check_price_table(rows, report):
    if len(rows) < 2:
        return
    _, headers = rows[0]
    price_columns = [i for i,h in enumerate(headers) if _PRICE_COL.search(h)]
    if not price_columns:
        return
    prices = {}
    for at, cells in rows[1:]:
        if all(re.fullmatch(r':?-{2,}:?', cell) for cell in cells):
            continue
        if len(cells) != len(headers):
            report(at,'价格表的列数和表头不一致。','核对表头与各行各列，防止将条件或价格混配。')
            continue
        subject = tuple(v for i,v in enumerate(cells) if i not in price_columns)
        for col in price_columns:
            label, value = headers[col], cells[col]
            if _BLANK.fullmatch(value):
                report(at,f'价格表的“{label}”为空。','请补齐该项的金额和适用条件，或明确说明为何不提供报价。')
                continue
            key = (subject, col)
            if key in prices and prices[key][0] != value:
                report(at,f'相同条件下的“{label}”与第 {prices[key][1]} 行不一致。','核实价格及币种、单位和生效条件。')
            else:
                prices[key] = (value, at)


FAQ_MARKER = '【问答】'


def notice_boundary(body):
    """Keep line numbers intact while separating the optional reference section."""
    lines = body.splitlines()
    markers = [i for i,line in enumerate(lines) if line.strip() == FAQ_MARKER]
    if body.count(FAQ_MARKER) != len(markers) or len(markers)>1:
        raise ValueError('请将【问答】单独写在一行，全文最多使用一次。')
    if markers:
        i = markers[0]
        if not any(line.strip() for line in lines[:i]) or not any(line.strip() for line in lines[i+1:]):
            raise ValueError('【问答】前须填写必播内容，后面须填写问答资料。')
        return i+1
    return len(lines)+1


def inspect_article(body, purpose):
    body = _text(body, '正文', MAX_BODY)
    if purpose not in _PURPOSES:
        raise ValueError('请选择产品介绍或客户通知。')
    issues = []
    def report(line, message, fix, severity='error'):
        issues.append(dict(severity=severity, location=f'第 {line} 行' if line else '全文',
                           message=message, fix=fix))

    if not body:
        report(0, '未填写正文。', '上传文件或粘贴本次通话的原文。')
        return issues
    if purpose == 'notice':
        try:
            notice_boundary(body)
        except ValueError as exc:
            report(0, str(exc), '没有问答资料时，请删除分隔行。')
    original_lines = body.split('\n')
    lines = [unicodedata.normalize('NFKC', line) for line in original_lines]
    facts = {}
    section, table = '', []
    periods = {}
    def remember(key, value, at):
        if key in facts and facts[key][0] != value:
            report(at, f'“{key[1]}”与第 {facts[key][1]} 行的数值或日期冲突。',
                   '核实唯一有效值；不同商品、版本或适用条件请分别标明。')
        else:
            facts[key] = (value, at)

    for i, raw in enumerate(lines):
        line, at = raw.strip(), i+1
        if line.startswith('|') and line.endswith('|'):
            table.append((at, [s.strip() for s in line[1:-1].split('|')]))
        elif table:
            _check_price_table(table, report)
            table = []
        if not line:
            continue
        if (line.startswith('#') or re.fullmatch(r'[^，,。.；;:：|{}]{2,28}[:：]', line)
                or re.fullmatch(r'(?:产品|商品|型号|款式)[ \w-]{1,25}',line)):
            section = line.strip('# :：')
        if '【待补原文:' in line:
            report(at, line, '对照源文件粘贴此处完整文字或表格；若仅为装饰图，核对后移除标记。')
        remainder = TOKEN.sub('', original_lines[i])
        if re.search(r'[｛｝]|\{\{|\}\}|\{[^{}\n]{1,32}\}', remainder):
            report(at, '客户字段的占位符不完整或名称无效。', '使用 {{预约时间}} 这样的字段名，或改为已核实的正文。')
        if _MISSING_VALUE.search(line) and not any(TOKEN.match(s) or _DATE_RE.match(s) or _PRICE.match(s)
                for s in _slice(lines,i+1,2)[:1]):
            report(at,'原文的价格或时间字段缺少具体值。','补齐该项数字、适用条件或客户字段。')
        near = _slice(lines, i+1, 8)
        if _TABLE_REF.search(line):
            tabular = [row for row in near if '|' in row or '\t' in row or re.search(r'\s{2,}',row)]
            if not (any(_PRICE.search(row) for row in tabular) or
                    (any(_PRICE_COL.search(row) for row in tabular) and any(re.search(r'\d',row) for row in tabular))):
                report(at, '正文引用了价格表，此处没有可核对的价格表数据。', '在引用处补入含价格、单位和条件的表格，或直接写明价格。')
        place = _PLACE.search(line)
        if place and not _has_address(line, near, place):
            report(at, '原文提到地址或地点，但没有给出可用的地址。', '填写明确地点，或写入 {{地点}} 并为每位客户填值。')
        for clause in re.split(r'[，,。；;！!？?\n]', line):
            for m in _AMOUNT_LABEL.finditer(clause):
                label, symbol, value, unit = m.groups()
                if not symbol and not unit:
                    continue
                subject = clause[:m.start()].strip(' #*：:的')
                qualifiers = clause[m.end():].strip(' 。')
                currency = '美元' if symbol == '$' or unit == '美元' else '元'
                remember((section, label, subject, qualifiers, currency), Decimal(value), at)
            previous = None
            for m in _DATE_RE.finditer(clause):
                label = _DATE_LABEL.search(clause[:m.start()])
                # Bare number pairs also denote ranges, ratios and opening hours.
                # A year, calendar unit or explicit date label disambiguates them.
                if not (m['year'] or m['sep']=='月' or m['unit'] or label
                        or previous and clause[previous[1]:m.start()].strip() in ('至','到','-','—','~','～')):
                    continue
                try:
                    parts = _date_parts(m)
                except ValueError:
                    report(at, '原文包含不存在的日历日期。', '核对年月日后重新检查。')
                    continue
                if label:
                    remember((section, label[1], clause[:label.start()].strip()), parts, at)
                    boundary = re.search(r'开始|生效|结束|截止',label[1])
                    if boundary:
                        subject = label[1][:boundary.start()]
                        edge = 'start' if boundary[0] in ('开始','生效') else 'end'
                        periods[(section,subject,edge)] = parts,at
                        other = 'end' if edge == 'start' else 'start'
                        previous_edge = periods.get((section,subject,other))
                        if not previous_edge and not subject:
                            candidates = [v for (s,k,e),v in periods.items() if s==section and e==other]
                            previous_edge = candidates[0] if len(candidates)==1 else None
                        if previous_edge:
                            start = parts if edge == 'start' else previous_edge[0]
                            end = parts if edge == 'end' else previous_edge[0]
                            if _earlier(end,start):
                                report(at,'结束或截止日期早于相应的开始日期。','核对起止日期及年份。')
                if previous:
                    left, left_end = previous
                    sep = clause[left_end:m.start()].strip()
                    if sep in ('至','到','-','—','~','～') and _earlier(parts,left):
                        report(at, '日期范围的结束日早于开始日。', '核对原文的年份及起止日期。')
                previous = parts, m.end()
    if table:
        _check_price_table(table,report)
    if _NOTICE.search(body) and _PROMOTION.search(body):
        report(0, '正文同时包含客户通知和主动推销内容。', '将两个用途拆成两篇文章，再为本批选择一篇。')
    if purpose == 'product' and not _PRICE.search(body):
        report(0, '文章未写明价格，客户问价时需要人工核实。', '如有正式价格，可补充单位和适用条件。', 'warning')
    return issues


def _missing(detail):
    return MISSING + detail + '】'


def _table(rows, location):
    if len(rows) < 2 or len(rows[0]) < 2 or any(len(row) != len(rows[0]) for row in rows):
        return _missing(location + '的表格行列不齐，请粘贴完整表格')
    if any(cell is None for row in rows for cell in row) or any(not str(c).strip() for c in rows[0]):
        return _missing(location + '含合并单元格或缺少列名，请粘贴含完整表头的表格')
    def row_text(cells):
        return '| ' + ' | '.join(re.sub(r'\s+', ' ', c.strip()).replace('|','｜') for c in cells) + ' |'
    return '\n'.join([row_text(rows[0]), row_text(['---'] * len(rows[0])), *(row_text(row) for row in rows[1:])])


def _word_document(data):
    from defusedxml import ElementTree as xml
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        info = archive.getinfo('word/document.xml')
        if info.file_size > MAX_WORD_XML:
            raise ValueError('Word 正文过大，请按事项拆成多篇。')
        with archive.open(info) as stream:
            document = stream.read(MAX_WORD_XML + 1)
        if len(document) > MAX_WORD_XML:
            raise ValueError('Word 正文过大，请按事项拆成多篇。')
        body = xml.fromstring(document, forbid_dtd=True).find(_W+'body')
        if body is None:
            raise ValueError('Word 文件没有可读取的正文，请另存为 DOCX 或粘贴原文。')

    def paragraph(node):
        parts = []
        def visit(el):
            tag = el.tag
            if tag == _W+'t':
                parts.append(el.text or '')
            elif tag in (_W+'br', _W+'cr', _W+'tab'):
                parts.append('\t' if tag == _W+'tab' else '\n')
            elif tag in (_W+'drawing', _W+'pict', _W+'object', _W+'footnoteReference', _W+'endnoteReference'):
                parts.append(_missing('此处为图片、对象或注释，请核对并补入其中的文字'))
            elif tag not in (_W+'del', _W+'moveFrom'):
                for child in el:
                    visit(child)
        visit(node)
        text = ''.join(parts).strip()
        style = node.find('./'+_W+'pPr/'+_W+'pStyle')
        heading = re.fullmatch(r'Heading\s*([1-6])', style.get(_W+'val',''), re.I) if style is not None else None
        if heading and text:
            return '#' * int(heading[1]) + ' ' + text
        return ('• ' if node.find('./'+_W+'pPr/'+_W+'numPr') is not None else '') + text

    blocks = []
    def block(el):
        if el.tag == _W+'p':
            blocks.append(paragraph(el))
        elif el.tag == _W+'tbl':
            location = 'Word 正文第 '+str(len(blocks)+1)+' 块'
            if any(n.tag in (_W+'gridSpan', _W+'vMerge', _W+'hMerge', _W+'tbl') for n in el.iter() if n is not el):
                blocks.append(_missing(location+'含嵌套或合并表格，请粘贴完整的列名及数据'))
            else:
                rows = [[' '.join(paragraph(p) for p in cell.iter(_W+'p')).strip()
                         for cell in row.findall(_W+'tc')] for row in el.findall(_W+'tr')]
                blocks.append(_table(rows, location))
        elif el.tag in (_W+'sdt', _W+'sdtContent', _W+'customXml', _W+'ins'):
            for child in el:
                block(child)
        elif el.tag == _W+'altChunk':
            blocks.append(_missing('Word 引用外部内容，请粘贴其文字'))
    for el in body:
        block(el)
    return '\n'.join(blocks)


def _pdf_document(data):
    import pdfplumber
    blocks = []
    size = 0
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        if len(pdf.pages) > 160:
            raise ValueError('PDF 超过 160 页，请按事项拆分后上传。')
        for index, page in enumerate(pdf.pages, 1):
            where = f'PDF 第 {index} 页'
            if len(page.chars) > MAX_BODY or len(page.edges) > 3500:
                raise ValueError(where+'排版过于复杂，请直接粘贴原文或价格表。')
            tables = page.find_tables()
            regions = [table.bbox for table in tables]
            def outside(obj):
                if obj['object_type'] != 'char':
                    return True
                x = (obj['x0'] + obj['x1']) / 2
                y = (obj['top'] + obj['bottom']) / 2
                return not any(left <= x < right and top <= y < bottom for left,top,right,bottom in regions)
            text_page = page.filter(outside) if tables else page
            parts = [(r['top'], r['x0'], r['text']) for r in text_page.extract_text_lines(return_chars=False)]
            for number, table in enumerate(tables, 1):
                parts.append((table.bbox[1], table.bbox[0], _table(table.extract(), f'{where}表 {number}')))
            for image in page.images:
                area = image['width'] * image['height']
                if not parts or area > page.width * page.height * .12:
                    parts.append((image['top'], image['x0'], _missing(where+'有图片内容，请核对并补入其中的文字或表格')))
                    break
            # Detect a likely unruled multi-column table that text extraction would flatten.
            # Repeated wide gaps across numeric rows have no reliable row/header association.
            numeric_rows = defaultdict(list)
            for word in text_page.extract_words():
                numeric_rows[round(word['top']/3)].append(word)
            ambiguous_rows = sum(
                any(b['x0']-a['x1'] > 22 for a,b in zip(words, words[1:]))
                and any(re.search(r'\d',w['text']) for w in words)
                for words in (sorted(line,key=lambda w:w['x0']) for line in numeric_rows.values()))
            page_text = '\n'.join(p[2] for p in sorted(parts))
            if ambiguous_rows >= 2 and not tables:
                page_text += '\n' + _missing(where+'有无边框的多列数据，请按列名粘贴核对后的表格')
            if re.search(r'\(cid:\d+\)|\ufffd',page_text):
                page_text += '\n' + _missing(where+'的字体无法正确解码，请粘贴可读原文')
            size += len(page_text)
            if size > MAX_BODY:
                raise ValueError('PDF 正文超过 60,000 字，请按事项拆分。')
            if page_text:
                blocks.append(page_text)
            page.close()
    return '\n\n'.join(blocks)


def _decode_text(data):
    if data.startswith((b'\xff\xfe', b'\xfe\xff')):
        return data.decode('utf-16')
    try:
        return data.decode('utf-8-sig')
    except UnicodeDecodeError:
        return data.decode('gb18030')


def extract_file(path):
    """Read just the selected document. No external links, macros, or OCR are executed."""
    path = Path(path)
    suffix = path.suffix.lower()
    if suffix not in ('.docx', '.txt', '.md', '.pdf') or not path.is_file():
        raise ValueError('请选择 DOCX、TXT、Markdown 或带文字层的 PDF 文件。')
    if path.stat().st_size > MAX_FILE:
        raise ValueError('文章文件超过 20 MiB，请按事项拆分后导入。')
    with path.open('rb') as stream:
        data = stream.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise ValueError('文章文件超过 20 MiB，请按事项拆分后导入。')
    try:
        if suffix == '.docx':
            text = _word_document(data)
        elif suffix == '.pdf':
            text = _pdf_document(data)
        else:
            text = _decode_text(data)
    except ImportError as err:
        raise ValueError('文档读取组件不完整，请使用完整发行包或直接粘贴原文。') from err
    except (UnicodeError, KeyError, zipfile.BadZipFile) as err:
        raise ValueError('文件编码或文件结构无法识别，请另存为支持的格式或粘贴原文。') from err
    except ValueError as err:
        # Only pass our user-facing extraction diagnostics, never parser/path internals.
        if str(err).startswith(('PDF ', 'Word ')):
            raise
        raise ValueError('未能解析文件，请检查是否损坏、加密，或直接粘贴原文。') from err
    except Exception as err:
        raise ValueError('未能解析文件，请检查是否损坏、加密，或直接粘贴原文。') from err
    body = _text(text, '文章正文', MAX_BODY)
    if not re.sub(r'【待补原文：[^】]*】', '', body).strip():
        raise ValueError('没有可提取的正文文字。扫描件或图片请先转换为文字，再粘贴原文。')
    warnings = list(dict.fromkeys(re.findall(r'【待补原文：([^】]+)】',body)))
    return dict(title=path.stem, body=body, purpose=suggest_purpose(body), source=path.name, warnings=warnings)


_SUMMARY = '''a.id, v.version, v.title, v.purpose, v.source, v.fields,
    (a.current_version=v.version AND a.enabled=1) AS enabled,
    CASE WHEN a.current_version=v.version THEN a.updated_at ELSE v.created_at END AS updated_at'''


def _public(row):
    if row is None:
        raise ValueError('文章或版本不存在，请刷新后重新选择。')
    result = dict(row)
    result.update(fields=json.loads(result['fields']), enabled=bool(result['enabled']))
    return result


def _positive(value):
    if type(value) is not int or value <= 0:
        raise ValueError('文章或版本标识无效。')
    return value


class ArticleBook:
    def __init__(self, store):
        self.store = store

    def list(self):
        with self.store._db() as db:
            rows = db.execute(f'''SELECT {_SUMMARY} FROM articles a JOIN article_versions v
                  ON v.article_id=a.id AND v.version=a.current_version ORDER BY a.updated_at DESC,a.id DESC''')
            return [_public(row) for row in rows]

    @staticmethod
    def _get(db, article_id, version=None):
        row = db.execute(f'''SELECT {_SUMMARY}, v.body FROM articles a JOIN article_versions v
                  ON v.article_id=a.id AND v.version=COALESCE(?,a.current_version) WHERE a.id=?''',
                         (version, article_id)).fetchone()
        return _public(row)

    def get(self, article_id, version=None):
        with self.store._db() as db:
            return self._get(db, _positive(article_id), _positive(version) if version is not None else None)

    def publish(self, title, body, purpose, article_id=None, expected_version=None, source=''):
        title, body, source = _text(title,'标题',200), _text(body,'正文',MAX_BODY), _text(source,'来源',300)
        if not title or not body or purpose not in _PURPOSES:
            raise ValueError('请填写文章标题、正文并选择用途。')
        if purpose == 'notice':
            notice_boundary(body)
        source = source or '粘贴正文'
        fields = json.dumps(article_fields(body),ensure_ascii=False)
        now = _now()
        with self.store._db(write=True) as db:
            if article_id is None:
                if expected_version is not None:
                    raise ValueError('新文章不能指定旧版本。')
                version = 1
                article_id = db.execute('INSERT INTO articles(current_version,enabled,updated_at) VALUES(1,1,?)',
                                        (now,)).lastrowid
            else:
                _positive(article_id)
                version = _positive(expected_version) + 1
                updated = db.execute('UPDATE articles SET current_version=?,enabled=1,updated_at=? WHERE id=? AND current_version=?',
                                     (version, now, article_id, expected_version))
                if not updated.rowcount:
                    raise ValueError('文章版本已变化，请重新打开文章核对。')
            db.execute('''INSERT INTO article_versions(article_id,version,title,body,purpose,source,fields,created_at)
                          VALUES(?,?,?,?,?,?,?,?)''',(article_id,version,title,body,purpose,source,fields,now))
            return self._get(db, article_id, version)

    def disable(self, article_id, expected_version):
        with self.store._db(write=True) as db:
            row = self._get(db, _positive(article_id))
            if row['version'] != _positive(expected_version):
                raise ValueError('文章版本已变化，请重新打开文章核对。')
            if row['enabled']:
                db.execute('UPDATE articles SET enabled=0,updated_at=? WHERE id=?', (_now(),article_id))
            return self._get(db, article_id)
