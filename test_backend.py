"""Exercise real indexing, persistent notes, citations, exports and localhost defenses."""
import io
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch
import zipfile

TEST_WORK=Path(__file__).resolve().parent/'.test-work'
TEST_WORK.mkdir(exist_ok=True)
TEMP = tempfile.TemporaryDirectory(prefix='reader-backend-',dir=TEST_WORK)
os.environ['READER_DATA_DIR'] = str(Path(TEMP.name)/'data')
os.environ['READER_NO_SCAN'] = '1'
import pymupdf
import app as server


class BackendTest(unittest.TestCase):
    def setUp(self):
        with server.connect() as con:
            con.execute('DELETE FROM docs')
            con.execute('DELETE FROM collections')
            con.execute("UPDATE settings SET value=? WHERE key='sources'",(json.dumps([TEMP.name]),))
        self.client = server.app.test_client()
        self.path = Path(TEMP.name)/'religion.pdf'
        with pymupdf.open() as doc:
            p=doc.new_page()
            p.insert_text((60,60),'Religion and experience',fontsize=18)
            p.insert_text((60,100),'The archive supports precise reading.',fontsize=12)
            p=doc.new_page()
            p.insert_text((60,60),'宗教经验与文本解释',fontname='china-s',fontsize=18)
            p.insert_text((60,100),'A second page with evidence and interpretation.',fontsize=12)
            doc.set_metadata({'title':'Religion and Experience','author':'Test Author'})
            doc.save(self.path)
        self.doc_id=server.ingest(self.path,TEMP.name)

    def req(self,path,method='get',**kwargs):
        response=getattr(self.client,method)(path,**kwargs)
        self.assertLess(response.status_code,400,response.get_data().decode('utf-8',errors='replace')[:500])
        return response

    def test_real_index_search_and_deduplicate(self):
        duplicate=Path(TEMP.name)/'another-name.pdf'
        shutil.copy2(self.path,duplicate)
        self.assertEqual(server.ingest(duplicate,TEMP.name),self.doc_id)
        result=self.req('/api/docs?q=宗教').get_json()
        self.assertEqual(result['total'],1)
        self.assertEqual(result['items'][0]['match_page'],2)
        self.assertIn('宗教',result['items'][0]['snippet'])
        self.assertEqual(result['items'][0]['duplicate_count'],1)
        result=self.req('/api/docs?q=precise').get_json()
        self.assertEqual(result['items'][0]['match_page'],1)
        result=self.req('/api/docs?q=Test%20Author').get_json()
        self.assertEqual(result['total'],1)
        result=self.req(f'/api/docs/{self.doc_id}/search?q=interpretation').get_json()
        self.assertEqual(result['hits'][0]['page'],2)

    def test_metadata_notes_and_filtered_exports_persist(self):
        doc=self.req(f'/api/docs/{self.doc_id}','patch',json={'title':'研究文本','author':'测试作者','year':'2026','page_offset':1,'read_page':2,'tags':['现象学'],'favorite':True}).get_json()
        self.assertEqual(doc['status'],'reading')
        self.assertEqual(doc['page_offset'],1)
        n=self.req(f'/api/docs/{self.doc_id}/notes','post',json={'page':2,'quote':'宗教经验','note':'经验与认知的区别','tags':['课程论文'],'rects':[[0.1,0.2,0.3,0.03]]}).get_json()
        self.req(f"/api/notes/{n['id']}",'patch',json={'note':'区别需要在材料中解释'})
        found=self.req('/api/notes?tag=课程论文&q=区别').get_json()['items']
        self.assertEqual(len(found),1)
        self.assertEqual(found[0]['title'],'研究文本')
        searched=self.req('/api/docs?q=区别').get_json()['items']
        self.assertEqual(searched[0]['match_page'],2)
        self.assertEqual(searched[0]['match_kind'],'note')
        markdown=self.req('/api/export?format=md&tag=课程论文').get_data(as_text=True)
        self.assertIn('第 1 页（PDF 第 2 页）',markdown)
        self.assertIn(f'#doc={self.doc_id}&page=2',markdown)
        self.assertIn('区别需要在材料中解释',markdown)
        self.assertNotIn('宗教经验',self.req('/api/export?format=md&tag=不存在').get_data(as_text=True))
        bib=self.req(f'/api/docs/{self.doc_id}/export?format=bib').get_data(as_text=True)
        self.assertIn('author = {测试作者}',bib)
        self.assertIn('year = {2026}',bib)
        self.req(f"/api/notes/{n['id']}",'delete')
        self.assertEqual(self.req('/api/notes').get_json()['items'],[])

    def test_binary_exports_and_backup(self):
        self.req(f'/api/docs/{self.doc_id}/outline','put',json={'items':[{'title':'开篇','page':1,'level':1},{'title':'解释','page':2,'level':1}]})
        content=self.req(f'/api/docs/{self.doc_id}/export?format=pdf').data
        with pymupdf.open(stream=content,filetype='pdf') as doc:
            self.assertEqual(doc.page_count,2)
            self.assertEqual(doc.get_toc()[1][1],'解释')
        response=self.req(f'/api/docs/{self.doc_id}/thumbnail')
        self.assertTrue(response.data.startswith(b'\x89PNG'))
        response.close()
        archive=self.req('/api/export?format=backup').data
        with zipfile.ZipFile(io.BytesIO(archive)) as z:
            self.assertIn('library.sqlite3',z.namelist())
            data=json.loads(z.read('library.json'))
            self.assertEqual(len(data['documents']),1)

    def test_localhost_security_and_input_validation(self):
        self.assertEqual(self.client.get('/api/status',headers={'Host':'evil.example'}).status_code,403)
        self.assertEqual(self.client.patch(f'/api/docs/{self.doc_id}',headers={'Origin':'https://evil.example'},json={'title':'changed'}).status_code,403)
        self.assertEqual(self.client.post(f'/api/docs/{self.doc_id}/notes',json={'page':999,'note':'bad'}).status_code,400)
        self.assertEqual(self.client.post(f'/api/docs/{self.doc_id}/notes',json={'page':1,'quote':'test','rects':[[-0.1,0,1,1]]}).status_code,400)
        self.assertEqual(self.client.get('/api/docs/999999/file').status_code,404)
        self.assertEqual(self.client.post('/api/translate',json={'text':''}).status_code,400)

    def test_upload_validation_and_unchanged_source(self):
        before=server.fingerprint(self.path)
        response=self.req('/api/import','post',data={'files':(io.BytesIO(b'not a PDF'),'bad.pdf')},content_type='multipart/form-data').get_json()
        self.assertTrue(response['errors'])
        response=self.req('/api/import','post',data={'files':(io.BytesIO(self.path.read_bytes()),'new.pdf')},content_type='multipart/form-data').get_json()
        self.assertEqual(response['imported'],[self.doc_id])
        self.assertEqual(server.fingerprint(self.path),before)
        self.assertEqual(self.req(f'/api/docs/{self.doc_id}/text?page=1').get_json()['label'],'PDF 第 1 页')

    def test_server_filters_count_before_pagination(self):
        with server.connect() as con:
            con.execute("UPDATE docs SET status='reading' WHERE id=?",(self.doc_id,))
            for i in range(5):
                con.execute("INSERT INTO docs(path,filename,source,title,page_count,has_text,status) VALUES(?,?,?,?,?,?,?)",
                    (str(self.path),f'extra{i}.pdf',TEMP.name,f'Extra {i}',2,0 if i<3 else 1,'done' if i<2 else 'reading'))
            con.execute('INSERT INTO files(path,doc_id,source,mtime,size) VALUES(?,?,?,?,?)',(str(Path(TEMP.name)/'copy.pdf'),self.doc_id,TEMP.name,0,0))
        for filter_by,count in [('reading',4),('done',2),('scanned',3),('duplicates',1)]:
            response=self.req('/api/docs?limit=1&filter='+filter_by).get_json()
            self.assertEqual(response['total'],count,filter_by)
            self.assertEqual(len(response['items']),1)
        second=self.req('/api/docs?limit=1&offset=1&filter=done').get_json()
        self.assertEqual(second['total'],2)
        self.assertEqual(len(second['items']),1)

    def test_ocr_outline_uses_only_real_cached_page(self):
        with server.connect() as con:
            con.execute("UPDATE pages SET text=?,ocr=1 WHERE doc_id=? AND page=2",('第一章 宗教经验\n一个完整的普通句子。\n1.1 概念辨析\n',self.doc_id))
        with patch.object(server.pdf_engine,'generate_outline',return_value={'items':[],'source':'needs_ocr'}):
            result=self.req(f'/api/docs/{self.doc_id}/outline','post',json={}).get_json()
        self.assertEqual(result['source'],'candidate')
        self.assertEqual(result['basis'],'ocr_pages')
        self.assertEqual(result['processed_pages'],1)
        self.assertEqual([i['page'] for i in result['items']],[2,2])
        self.assertEqual(result['items'][0]['title'],'第一章 宗教经验')
        with server.connect() as con:
            con.execute("UPDATE pages SET text=? WHERE doc_id=? AND page=2",('普通段落，不含章节标题。',self.doc_id))
        with patch.object(server.pdf_engine,'generate_outline',return_value={'items':[],'source':'needs_ocr'}):
            result=self.req(f'/api/docs/{self.doc_id}/outline','post',json={}).get_json()
        self.assertEqual(result['items'],[])
        self.assertEqual(result['source'],'needs_ocr')

    def test_added_source_preserves_existing_sources(self):
        before=server.sources()
        folder=Path(TEMP.name)/'new-source'; folder.mkdir(exist_ok=True)
        with patch.object(server,'launch_scan',return_value=True):
            self.req('/api/scan','post',json={'paths':[str(folder)]})
        after=server.sources()
        self.assertTrue(all(p in after for p in before))
        self.assertIn(str(folder.resolve()),after)

    def test_engine_backfill_once_preserves_manual_changes(self):
        with server.connect() as con:
            con.execute("DELETE FROM settings WHERE key='engine_version'")
            con.execute("UPDATE docs SET title='someTitle',author='someAuthor',metadata_edited=0,outline='[]',outline_source='candidate' WHERE id=?",(self.doc_id,))
            cur=con.execute("INSERT INTO docs(path,filename,source,title,author,page_count,has_text,metadata_edited,outline,outline_source) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (str(self.path),'manual.pdf',TEMP.name,'Manual','Owner',2,1,1,'[{"title":"人工目录","page":1,"level":1}]','manual'))
            manual_id=cur.lastrowid
        with patch.object(server.pdf_engine,'generate_outline',return_value={'items':[{'title':'自动候选','page':2,'level':1}],'source':'candidate'}) as generator:
            server.backfill_engine_v3()
            server.backfill_engine_v3()
            self.assertEqual(generator.call_count,1)
        with server.connect() as con:
            old=con.execute('SELECT title,author,outline_source FROM docs WHERE id=?',(self.doc_id,)).fetchone()
            manual=con.execute('SELECT author,outline_source,outline FROM docs WHERE id=?',(manual_id,)).fetchone()
            version=con.execute("SELECT value FROM settings WHERE key='engine_version'").fetchone()[0]
        self.assertEqual(old['author'],'')
        self.assertEqual(old['title'],'religion')
        self.assertEqual(old['outline_source'],'candidate')
        self.assertEqual(manual['author'],'Owner')
        self.assertEqual(manual['outline_source'],'manual')
        self.assertIn('人工目录',manual['outline'])
        self.assertEqual(version,'3')

    def test_ocr_coordinates_and_export_are_persisted(self):
        result={'text':'Recognized text','words':[{'text':'Recognized text','bbox':[.1,.2,.4,.03],'confidence':.98}],
                'width':1200,'height':1600,'engine':'rapidocr'}
        with patch.object(server.pdf_engine,'ocr_page',return_value=result):
            response=self.req(f'/api/docs/{self.doc_id}/ocr','post',json={'page':1}).get_json()
        self.assertEqual(response['words'],result['words'])
        cached=self.req(f'/api/docs/{self.doc_id}/text?page=1').get_json()
        self.assertEqual(cached['height'],1600)
        self.assertEqual(cached['engine'],'rapidocr')
        self.assertEqual(cached['words'],result['words'])
        with patch.object(server.pdf_engine,'export_pdf',return_value=b'%PDF-test') as exporter:
            self.req(f'/api/docs/{self.doc_id}/export?format=pdf&ocr=1')
        self.assertEqual(exporter.call_args.kwargs['ocr_pages'][0]['words'],result['words'])

    def test_ocr_job_cancel_and_resume_skips_completed_pages(self):
        with patch.object(server.threading,'Thread'):
            job=self.req(f'/api/docs/{self.doc_id}/ocr-job','post',json={'start':1,'end':2}).get_json()
        def recognize_and_cancel(path,page):
            self.req('/api/jobs/'+job['id']+'/cancel','post',json={})
            return {'text':'page one','words':[],'width':100,'height':200}
        with patch.object(server.pdf_engine,'ocr_page',side_effect=recognize_and_cancel):
            server.run_ocr_job(job['id'])
        cancelled=self.req('/api/jobs/'+job['id']).get_json()
        self.assertEqual(cancelled['status'],'cancelled')
        self.assertEqual(cancelled['done'],1)
        with patch.object(server.threading,'Thread'):
            resumed=self.req(f'/api/docs/{self.doc_id}/ocr-job','post',json={'start':1,'end':2}).get_json()
            duplicate=self.req(f'/api/docs/{self.doc_id}/ocr-job','post',json={'start':1,'end':2}).get_json()
        self.assertEqual(duplicate['id'],resumed['id'])
        self.assertTrue(duplicate['existing'])
        with patch.object(server.pdf_engine,'ocr_page',return_value={'text':'page two','words':[]}) as recognizer:
            server.run_ocr_job(resumed['id'])
        completed=self.req('/api/jobs/'+resumed['id']).get_json()
        self.assertEqual(completed['status'],'completed')
        self.assertEqual(completed['done'],2)
        self.assertEqual(completed['skipped'],1)
        self.assertEqual(recognizer.call_args.args[1],2)
        self.assertEqual(self.req('/api/jobs?doc_id='+str(self.doc_id)).get_json()['items'][0]['doc_id'],self.doc_id)

    def test_interrupted_job_can_be_restarted_after_initialization(self):
        with patch.object(server.threading,'Thread'):
            job=self.req(f'/api/docs/{self.doc_id}/ocr-job','post',json={'start':1,'end':1}).get_json()
        server.init_db()
        self.assertEqual(self.req('/api/jobs/'+job['id']).get_json()['status'],'interrupted')
        with patch.object(server.threading,'Thread'):
            replacement=self.req(f'/api/docs/{self.doc_id}/ocr-job','post',json={'start':1,'end':1}).get_json()
        self.assertNotEqual(job['id'],replacement['id'])

    def test_ocr_contents_calibration_requirement_is_returned(self):
        server.save_ocr_page(self.doc_id,1,{'text':'CONTENTS\n1. Introduction ... 1\n2. Conclusion ... 2','words':[]})
        with patch.object(server.pdf_engine,'generate_outline',return_value={'items':[],'source':'needs_ocr'}):
            result=self.req(f'/api/docs/{self.doc_id}/outline','post',json={}).get_json()
        self.assertTrue(result['needs_page_calibration'])
        self.assertEqual(result['items'],[])
        self.assertEqual(len(result['printed_entries']),2)
        self.assertIn('校准',result['notice'])
        self.req(f'/api/docs/{self.doc_id}','patch',json={'page_offset':0})
        with patch.object(server.pdf_engine,'generate_outline',return_value={'items':[],'source':'needs_ocr'}):
            result=self.req(f'/api/docs/{self.doc_id}/outline','post',json={}).get_json()
        self.assertEqual([item['page'] for item in result['items']],[1,2])

    def test_simplified_query_finds_traditional_text_without_rewriting(self):
        original='對宗教經驗的詮釋學分析。'
        with server.connect() as con:
            con.execute('UPDATE pages SET text=? WHERE doc_id=? AND page=2',(original,self.doc_id))
        for query,expected in [('经验','經驗'),('诠释学','詮釋學')]:
            result=self.req('/api/docs?q='+query).get_json()
            self.assertEqual(result['total'],1)
            self.assertEqual(result['items'][0]['match_page'],2)
            self.assertIn(expected,result['items'][0]['snippet'])
            inside=self.req(f'/api/docs/{self.doc_id}/search?q='+query).get_json()
            self.assertEqual(inside['hits'][0]['page'],2)
        self.assertEqual(self.req(f'/api/docs/{self.doc_id}/text?page=2').get_json()['text'],original)

    def test_traditional_query_finds_simplified_metadata_and_notes(self):
        self.req(f'/api/docs/{self.doc_id}','patch',json={'title':'经验与解释','author':'诠释研究者'})
        self.req(f'/api/docs/{self.doc_id}/notes','post',json={'page':1,'quote':'诠释须保留经验的语境','note':'两者的关系需要展开','tags':['经验']})
        for query in ['經驗與解釋','詮釋研究者']:
            self.assertEqual(self.req('/api/docs?q='+query).get_json()['total'],1)
        result=self.req('/api/docs?q=詮釋').get_json()['items'][0]
        self.assertEqual(result['match_kind'],'note')
        self.assertEqual(result['match_page'],1)
        self.assertIn('诠释',result['snippet'])
        self.assertEqual(len(self.req('/api/notes?q=詮釋').get_json()['items']),1)
        self.assertIn('诠释须保留经验的语境',self.req('/api/export?format=md&q=詮釋').get_data(as_text=True))
        self.assertEqual(self.req('/api/notes?tag=經驗').get_json()['items'],[])

    def test_acknowledge_changed_content_requires_explicit_false(self):
        with server.connect() as con:
            con.execute('UPDATE docs SET content_changed=1 WHERE id=?',(self.doc_id,))
        self.assertEqual(self.req(f'/api/docs/{self.doc_id}').get_json()['content_changed'],1)
        self.assertEqual(self.client.patch(f'/api/docs/{self.doc_id}',json={'content_changed':True}).status_code,400)
        self.assertEqual(self.req(f'/api/docs/{self.doc_id}','patch',json={'content_changed':False}).get_json()['content_changed'],0)

    def test_replaced_canonical_duplicate_keeps_old_record_on_original_copy(self):
        original=self.path.read_bytes()
        remaining=Path(TEMP.name)/'remaining-original.pdf'
        remaining.write_bytes(original)
        self.assertEqual(server.ingest(remaining,TEMP.name),self.doc_id)
        with pymupdf.open() as changed:
            page=changed.new_page()
            page.insert_text((60,60),'Different document after a path was overwritten.')
            changed.set_metadata({'title':'Revised file'})
            updated=changed.tobytes()
        self.path.write_bytes(updated)
        revised_id=server.ingest(self.path,TEMP.name)
        self.assertNotEqual(revised_id,self.doc_id)
        self.assertEqual(Path(server.doc_path(self.doc_id)),remaining)
        self.assertEqual(Path(server.doc_path(revised_id)),self.path)
        response=self.req(f'/api/docs/{self.doc_id}/file')
        self.assertEqual(response.data,original); response.close()
        response=self.req(f'/api/docs/{revised_id}/file')
        self.assertEqual(response.data,updated); response.close()
        remaining.unlink()
        self.assertEqual(self.client.get(f'/api/docs/{self.doc_id}/file').status_code,404)

    def test_folder_facets_use_all_copies_and_distinct_documents(self):
        root_a=Path(TEMP.name)/'Library'; course=root_a/'SampleCourse'/'示例分组'
        root_b=Path(TEMP.name)/'Downloads'; course.mkdir(parents=True,exist_ok=True); root_b.mkdir(exist_ok=True)
        for path,source in [(course/'alternate-title.pdf',root_a),(course/'same-again.pdf',root_a),(root_b/'copy.pdf',root_b)]:
            shutil.copy2(self.path,path)
            self.assertEqual(server.ingest(path,str(source)),self.doc_id)
        with server.connect() as con:
            con.execute("UPDATE settings SET value=? WHERE key='sources'",(json.dumps([str(root_a),str(root_b),str(root_a/'empty')]),))
        result=self.req('/api/library-facets').get_json()
        self.assertEqual([node['count'] for node in result['roots']],[1,1])
        nested=result['roots'][0]['children'][0]['children'][0]
        self.assertEqual((nested['name'],nested['count']),('示例分组',1))
        listing=self.req('/api/docs',query_string={'folder':str(root_a/'SampleCourse'),'limit':1}).get_json()
        self.assertEqual(listing['total'],1)
        self.assertEqual(listing['items'][0]['folder_path'],'SampleCourse/示例分组')
        self.assertEqual(self.req('/api/docs',query_string={'folder':str(root_a/'SampleCourse'),'folder_exact':1}).get_json()['total'],0)
        self.assertEqual(self.req('/api/docs',query_string={'folder':str(course),'folder_exact':1}).get_json()['total'],1)
        self.assertEqual(self.req('/api/docs',query_string={'folder':str(root_a/'SampleCour')}).get_json()['total'],0)
        for query in ['SampleCourse','示例分组','alternate-title']:
            self.assertEqual(self.req('/api/docs',query_string={'q':query,'search_in':'metadata'}).get_json()['total'],1)
            self.assertEqual(self.req('/api/docs',query_string={'q':query,'search_in':'fulltext'}).get_json()['total'],0)

    def test_search_fields_and_sort_combine_with_collection_folder_and_status(self):
        self.req(f'/api/docs/{self.doc_id}/notes','post',json={'page':2,'note':'OnlyNotesToken'})
        for field,query,total in [('metadata','precise',0),('fulltext','precise',1),('notes','precise',0),('notes','OnlyNotesToken',1),('metadata','OnlyNotesToken',0),('all','OnlyNotesToken',1)]:
            result=self.req('/api/docs',query_string={'search_in':field,'q':query}).get_json()
            self.assertEqual(result['total'],total,(field,query))
            if field=='notes' and total: self.assertEqual(result['items'][0]['match_page'],2)
        with server.connect() as con:
            con.execute("UPDATE docs SET title='Zulu',author='A Author',year='1990',status='unread',created_at='2020-01-01',last_read='2025-01-01' WHERE id=?",(self.doc_id,))
            cur=con.execute("INSERT INTO docs(path,filename,source,title,author,year,status,created_at,last_read,page_count) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (str(Path(TEMP.name)/'alpha.pdf'),'alpha.pdf',TEMP.name,'Alpha','Z Author','2025','done','2026-01-01','2024-01-01',1))
            second=cur.lastrowid
            con.execute('INSERT INTO files(path,doc_id,source,mtime,size) VALUES(?,?,?,?,?)',(str(Path(TEMP.name)/'alpha.pdf'),second,TEMP.name,0,0))
        collection=self.req('/api/collections','post',json={'name':'Course'}).get_json()['id']
        self.req(f'/api/collections/{collection}/documents','post',json={'doc_ids':[self.doc_id,second],'action':'add'})
        for sort,expected in [('title',second),('author',self.doc_id),('year',second),('recent',self.doc_id),('added',second)]:
            result=self.req('/api/docs',query_string={'collection_id':collection,'folder':TEMP.name,'sort':sort,'limit':1}).get_json()
            self.assertEqual(result['total'],2); self.assertEqual(result['items'][0]['id'],expected,sort)
        result=self.req('/api/docs',query_string={'collection_id':collection,'folder':TEMP.name,'sort':'title','filter':'unread'}).get_json()
        self.assertEqual([d['id'] for d in result['items']],[self.doc_id])
        self.assertEqual(self.req('/api/docs?scope=notes').get_json()['total'],1)

    def test_collections_and_batch_tags_preserve_documents_and_other_memberships(self):
        first=self.req('/api/collections','post',json={'name':'First'}).get_json()['id']
        other=self.req('/api/collections','post',json={'name':'Second'}).get_json()['id']
        self.assertEqual(self.client.post('/api/collections',json={'name':'first'}).status_code,409)
        for cid in [first,other]:
            result=self.req(f'/api/collections/{cid}/documents','post',json={'doc_ids':[self.doc_id,self.doc_id],'action':'add'}).get_json()
            self.assertEqual(result['count'],1); self.assertEqual(result['changed'],1)
        self.req(f'/api/collections/{other}','patch',json={'name':'Renamed'})
        self.req(f'/api/docs/{self.doc_id}','patch',json={'tags':['keep','remove']})
        self.req('/api/docs/batch','post',json={'doc_ids':[self.doc_id],'add_tags':['keep','new','new'],'remove_tags':['remove'],'status':'done'})
        doc=self.req(f'/api/docs/{self.doc_id}').get_json()
        self.assertEqual(doc['tags'],['keep','new']); self.assertEqual(doc['status'],'done'); self.assertEqual(len(doc['collections']),2)
        self.assertEqual(self.client.post('/api/docs/batch',json={'doc_ids':[self.doc_id,999999],'status':'reading'}).status_code,404)
        self.assertEqual(self.req(f'/api/docs/{self.doc_id}').get_json()['status'],'done')
        facets=self.req('/api/library-facets').get_json()
        self.assertEqual(facets['loose_count'],0); self.assertEqual(facets['tags'],[{'name':'keep','count':1},{'name':'new','count':1}])
        self.req(f'/api/collections/{first}/documents','post',json={'doc_ids':[self.doc_id],'action':'remove'})
        self.assertEqual(self.req('/api/docs',query_string={'collection_id':first}).get_json()['total'],0)
        self.assertEqual(self.req('/api/docs',query_string={'collection_id':other}).get_json()['total'],1)
        self.req(f'/api/collections/{other}','delete')
        self.assertEqual(self.req('/api/docs?collection_id=none').get_json()['total'],1)
        self.assertEqual(self.req('/api/library-facets').get_json()['loose_count'],1)
        self.assertTrue(self.path.exists())
        self.assertEqual(self.req(f'/api/docs/{self.doc_id}/text?page=2').get_json()['page'],2)

    def test_collection_migration_preserves_existing_reading_data(self):
        self.req(f'/api/docs/{self.doc_id}','patch',json={'title':'User title','tags':['original'],'read_page':2})
        note=self.req(f'/api/docs/{self.doc_id}/notes','post',json={'page':1,'note':'Keep my note'}).get_json()
        with server.connect() as con:
            before=[tuple(r) for r in con.execute('SELECT page,text FROM pages WHERE doc_id=? ORDER BY page',(self.doc_id,))]
            con.execute('DROP TABLE doc_collections'); con.execute('DROP TABLE collections')
        server.init_db()
        collection=self.req('/api/collections','post',json={'name':'After migration'}).get_json()['id']
        self.req(f'/api/collections/{collection}/documents','post',json={'doc_ids':[self.doc_id],'action':'add'})
        server.init_db()
        doc=self.req(f'/api/docs/{self.doc_id}').get_json()
        self.assertEqual((doc['title'],doc['tags'],doc['read_page']),('User title',['original'],2))
        self.assertEqual(doc['notes'][0]['id'],note['id']); self.assertEqual(doc['collections'][0]['id'],collection)
        with server.connect() as con:
            self.assertEqual([tuple(r) for r in con.execute('SELECT page,text FROM pages WHERE doc_id=? ORDER BY page',(self.doc_id,))],before)

    def test_display_fallback_preserves_manual_titles_and_orders_numbered_folders(self):
        for title in ['(anonymous)','anonymous','untitled','538.tif','674.tif','CHS-8-cook.qxd']:
            with server.connect() as con:
                con.execute('UPDATE docs SET title=?,metadata_edited=0 WHERE id=?',(title,self.doc_id))
            self.assertEqual(self.req(f'/api/docs/{self.doc_id}').get_json()['title'],'religion')
            with server.connect() as con:
                self.assertEqual(con.execute('SELECT title FROM docs WHERE id=?',(self.doc_id,)).fetchone()[0],title)
        self.req(f'/api/docs/{self.doc_id}','patch',json={'title':'untitled'})
        self.assertEqual(self.req(f'/api/docs/{self.doc_id}').get_json()['title'],'untitled')
        with server.connect() as con:
            con.execute("UPDATE docs SET title='Meaningful title',metadata_edited=0 WHERE id=?",(self.doc_id,))
            for prefix in ['一','三','二','五','六','四','十','十一']:
                con.execute('INSERT INTO files(path,doc_id,source,mtime,size) VALUES(?,?,?,?,?)',
                    (str(Path(TEMP.name)/(prefix+'、主题')/'copy.pdf'),self.doc_id,TEMP.name,0,0))
        self.assertEqual(self.req(f'/api/docs/{self.doc_id}').get_json()['title'],'Meaningful title')
        tree=self.req('/api/library-facets').get_json()['roots'][0]
        self.assertEqual([child['name'] for child in tree['children']],
            [prefix+'、主题' for prefix in ['一','二','三','四','五','六','十','十一']])


if __name__=='__main__':
    try: unittest.main(verbosity=2)
    finally: TEMP.cleanup()
