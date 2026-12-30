import io
from importlib.util import find_spec
import tempfile
import unittest
from unittest.mock import MagicMock, patch
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from xml.sax.saxutils import escape

from backend.dialogue.article_book import ArticleBook, _word_document, article_fields, extract_file, inspect_article, suggest_purpose
from backend.storage.store import Store


def word_file(path, blocks):
    p = lambda text: '<w:p><w:r><w:t>' + escape(text) + '</w:t></w:r></w:p>'
    pieces = []
    for item in blocks:
        if isinstance(item,str):
            pieces.append(p(item))
        else:
            pieces.append('<w:tbl>' + ''.join('<w:tr>' + ''.join('<w:tc>'+p(c)+'</w:tc>' for c in row)
                          + '</w:tr>' for row in item) + '</w:tbl>')
    document = '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>' + ''.join(pieces) + '</w:body></w:document>'
    with zipfile.ZipFile(path,'w') as z:
        z.writestr('word/document.xml',document)


def pdf_file(path, streams):
    # Each stream is a real PDF page. A small, self-contained fixture needs no PDF writer.
    objects = [b'<</Type/Catalog/Pages 2 0 R>>', b'', b'<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>']
    page_ids = []
    for stream in streams:
        page_id = len(objects)+1
        page_ids.append(str(page_id).encode() + b' 0 R')
        raw = stream.encode('ascii')
        objects.extend([
            b'<</Type/Page/Parent 2 0 R/MediaBox[0 0 400 500]/Resources<</Font<</F1 3 0 R>>>>/Contents '
            + str(page_id+1).encode()+b' 0 R>>',
            b'<</Length '+str(len(raw)).encode()+b'>>\nstream\n'+raw+b'\nendstream'])
    objects[1] = b'<</Type/Pages/Kids['+b' '.join(page_ids)+b']/Count '+str(len(page_ids)).encode()+b'>>'
    out = io.BytesIO()
    out.write(b'%PDF-1.4\n')
    offsets = []
    for i, obj in enumerate(objects,1):
        offsets.append(out.tell()); out.write(f'{i} 0 obj\n'.encode()+obj+b'\nendobj\n')
    xref = out.tell()
    out.write(f'xref\n0 {len(objects)+1}\n0000000000 65535 f \n'.encode())
    for offset in offsets:
        out.write(f'{offset:010d} 00000 n \n'.encode())
    out.write(f'trailer\n<</Root 1 0 R/Size {len(objects)+1}>>\nstartxref\n{xref}\n%%EOF'.encode())
    path.write_bytes(out.getvalue())


class ArticleEditions(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.book = ArticleBook(Store(tmp.name))

    def test_historical_sources_unchanged_on_edit_and_disable(self):
        first = self.book.publish('预约', '请于{{预约时间}}到{{地点}}。', 'notice')
        aid = first['id']
        self.assertEqual(first['fields'],['预约时间','地点'])
        second = self.book.publish('预约新版','明天到{{地点}}。','notice',aid,1,'新资料.docx')
        self.assertEqual(second['version'],2)
        self.assertEqual(self.book.list()[0]['source'],'新资料.docx')
        self.assertNotIn('body',self.book.list()[0])
        old = self.book.get(aid,1)
        self.assertEqual(old['body'],first['body'])
        self.assertFalse(old['enabled'])
        with self.assertRaises(ValueError):
            self.book.disable(aid,1)
        self.assertFalse(self.book.disable(aid,2)['enabled'])
        self.assertEqual(self.book.get(aid,2)['body'],second['body'])
        self.assertEqual(ArticleBook(self.book.store).get(aid),self.book.get(aid,2))

    def test_concurrent_publish_prevents_stale_overwrite(self):
        article = self.book.publish('A','原文','product')
        def edit(i):
            try:
                return self.book.publish('A',str(i),'product',article['id'],1)['version']
            except ValueError:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(pool.map(edit,[1,2]),[2,None])


class ArticleChecks(unittest.TestCase):
    def errors(self, body, purpose='product'):
        issues = inspect_article(body,purpose)
        for item in issues:
            self.assertTrue(all(item[k] for k in ('severity','message','location','fix')))
        return [i['message'] for i in issues if i['severity']=='error']

    def test_promises_and_conditions(self):
        table = '优惠价见下表。\n| 适用客户 | 价格 |\n| --- | --- |\n| 普通客户 | 99元 |\n| 会员 | 79元 |'
        self.assertFalse(self.errors(table))
        self.assertTrue(self.errors(table.split('\n')[0]))
        self.assertTrue(self.errors(table + '\n| 会员 | 69元 |'))
        self.assertTrue(self.errors('请到以下地址报到。\n预约时间：12月4日。','notice'))
        self.assertFalse(self.errors('请到以下地址报到。\n静安门店','notice'))
        self.assertFalse(self.errors('预约提醒：{{预约时间}}。\n地点：{{地点}}','notice'))
        self.assertTrue(self.errors('预约提醒：{{预约时间}，请准时到店。','notice'))
        self.assertTrue(self.errors('标准价：299元。标准价：199元。'))
        self.assertFalse(self.errors('标准价：299元，会员价：199元。'))
        self.assertTrue(self.errors('活动开始日期：2026-12-22，结束日期：2026-12-21。','notice'))
        self.assertTrue(self.errors('活动日期：2月30日。','notice'))
        self.assertTrue(self.errors('报名日期为2026-12-22至2026-12-20。','notice'))
        self.assertTrue(self.errors('预约提醒，请在预约时间到场。同时新品促销，欢迎选购。','notice'))
        self.assertFalse(self.errors('这是一款便携耳机。'))
        self.assertEqual(inspect_article('这是一款便携耳机。','product')[0]['severity'],'warning')
        self.assertEqual(suggest_purpose('这是到店预约提醒'),'notice')
        self.assertEqual(suggest_purpose('新品价格如下'),'product')
        self.assertEqual(article_fields('{{地点}}、{{日期}}，再到{{地点}}。'),['地点','日期'])

    def test_full_width_braces_and_ambiguous_numeric_ranges(self):
        from backend.dialogue.article_dialogue import ArticleDialogue
        body = '预约时间为｛｛预约时间｝｝。'
        self.assertTrue(self.errors(body,'notice'))
        with self.assertRaisesRegex(ValueError, '半角'):
            article_fields(body)
        with self.assertRaisesRegex(ValueError, '半角'):
            ArticleDialogue({'body':body}, {'预约时间':'周五'})
        self.assertFalse(self.errors('续航15-20分钟，工作温度0-40℃，提供24/7服务。'))
        self.assertTrue(self.errors('活动日期：2/30。'))
        self.assertTrue(self.errors('活动在2026-13-30举行。'))


class ArticleImports(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_word_text_order_and_prices(self):
        file = self.dir/'新品.docx'
        word_file(file,['开场。','价格见下表。',[['档位','价格'],['标准','299元'],['会员','199元']],'结束。'])
        result = extract_file(file)
        self.assertEqual(result['title'],'新品')
        self.assertEqual(result['source'],'新品.docx')
        self.assertEqual(result['body'],'开场。\n价格见下表。\n| 档位 | 价格 |\n| --- | --- |\n| 标准 | 299元 |\n| 会员 | 199元 |\n结束。')
        self.assertFalse(result['warnings'])

    def test_word_heading_styles_preserve_separate_products(self):
        file = self.dir/'商品.docx'
        blocks = ''.join(f'<w:p><w:pPr><w:pStyle w:val="Heading{level}"/></w:pPr>'
                         f'<w:r><w:t>商品{level}</w:t></w:r></w:p>'
                         f'<w:p><w:r><w:t>标准价{level}99元。</w:t></w:r></w:p>' for level in (1,6))
        with zipfile.ZipFile(file,'w') as archive:
            archive.writestr('word/document.xml', '<w:document xmlns:w="http://schemas.openxmlformats.org/'
                             'wordprocessingml/2006/main"><w:body>'+blocks+'</w:body></w:document>')
        result = extract_file(file)
        self.assertEqual(result['body'], '# 商品1\n标准价199元。\n###### 商品6\n标准价699元。')
        self.assertFalse(inspect_article(result['body'],'product'))

    def test_word_xml_stream_limit_is_enforced_independently_of_metadata(self):
        archive = MagicMock()
        archive.getinfo.return_value.file_size = 1
        stream = archive.open.return_value.__enter__.return_value
        stream.read.return_value = b'x'*33
        with patch('backend.dialogue.article_book.zipfile.ZipFile') as zipper, patch('backend.dialogue.article_book.MAX_WORD_XML',32):
            zipper.return_value.__enter__.return_value = archive
            with self.assertRaisesRegex(ValueError, '过大'):
                _word_document(b'')
        stream.read.assert_called_once_with(33)

    def test_plain_text_and_markup_are_data(self):
        for suffix,enc in [('.txt','gb18030'),('.md','utf-8-sig'),('.txt','utf-16')]:
            file = self.dir/('文章'+suffix)
            content = '预约提醒。\n<script>never execute</script>\n- {{地点}}'
            file.write_bytes(content.encode(enc))
            self.assertEqual(extract_file(file)['body'],content)

    @unittest.skipUnless(find_spec('pdfplumber'), '需要 pdfplumber 解析 PDF')
    def test_pdf_preserves_table_and_text_order(self):
        file = self.dir/'handbook.pdf'
        streams = ['''BT /F1 14 Tf 25 470 Td (Intro) Tj ET
20 440 m 280 440 l S 20 410 m 280 410 l S 20 380 m 280 380 l S
20 440 m 20 380 l S 130 440 m 130 380 l S 280 440 m 280 380 l S
BT /F1 12 Tf 26 420 Td (Tier) Tj ET BT /F1 12 Tf 140 420 Td (Price) Tj ET
BT /F1 12 Tf 26 390 Td (Member) Tj ET BT /F1 12 Tf 140 390 Td (99 USD) Tj ET
BT /F1 14 Tf 25 350 Td (Conclusion) Tj ET''']
        pdf_file(file,streams)
        result = extract_file(file)
        self.assertEqual(result['body'],'Intro\n| Tier | Price |\n| --- | --- |\n| Member | 99 USD |\nConclusion')

    @unittest.skipUnless(find_spec('pdfplumber'), '需要 pdfplumber 解析 PDF')
    def test_pdf_unruled_price_table_is_marked_for_correction(self):
        file = self.dir/'unruled.pdf'
        pdf_file(file,['''BT /F1 12 Tf 25 400 Td (Standard) Tj ET BT /F1 12 Tf 190 400 Td (199) Tj ET
                           BT /F1 12 Tf 25 380 Td (Member) Tj ET BT /F1 12 Tf 190 380 Td (99) Tj ET'''])
        result = extract_file(file)
        self.assertTrue(result['warnings'])
        self.assertTrue(any(r['severity']=='error' for r in inspect_article(result['body'],'product')))

    @unittest.skipUnless(find_spec('pdfplumber'), '需要 pdfplumber 解析 PDF')
    def test_pdf_scanned_document_and_mixed_pages(self):
        file = self.dir/'scan.pdf'
        scan = 'q 320 0 0 420 0 0 cm BI /W 1 /H 1 /CS /RGB /BPC 8 /F /ASCIIHexDecode ID FFFFFF> EI Q'
        pdf_file(file,[scan])
        with self.assertRaisesRegex(ValueError,'扫描件'):
            extract_file(file)
        pdf_file(file,['BT /F1 14 Tf 25 450 Td (Introduction.) Tj ET',scan])
        result = extract_file(file)
        self.assertIn('PDF 第 2 页',result['body'])
        self.assertTrue(result['warnings'])

    def test_malformed_file_is_not_loaded(self):
        file = self.dir/'bad.docx'
        file.write_bytes(b'broken')
        with self.assertRaises(ValueError):
            extract_file(file)
        with zipfile.ZipFile(file,'w') as z:
            z.writestr('word/document.xml','<!DOCTYPE word [<!ENTITY t "local value">]><word/>')
        with self.assertRaises(ValueError):
            extract_file(file)
