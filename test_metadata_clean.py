import unittest
from metadata_clean import clean_title,clean_author


class MetadataCleanupTest(unittest.TestCase):
    def test_exact_placeholders_and_generator_names(self):
        for value in ['a','标题','someTitle','NONE','null','ssreader','未命名图书','SSReader Print.','JNS 37_FM.indd','c59-000435p.pm','Microsoft Word - draft.doc','FIT Document(E:\\print.FIT)','0199773556.pdf']:
            with self.subTest(value=value):
                self.assertEqual(clean_title(value,'有用的文献名.pdf'),'有用的文献名')

    def test_encoding_damage_falls_back_without_guessing(self):
        for value in ['<B2C4A44BB4C12E706466>','<4D6963726F736F667420576F7264>','ÃÀÑ§ £¨µÚÒ»¾í£©','PhÃ©nomÃ©nologie de la perception']:
            with self.subTest(value=value):
                self.assertEqual(clean_title(value,'原文件名.pdf'),'原文件名')

    def test_valid_titles_remain_verbatim(self):
        for value in ['L’Être et le Néant','Phénoménologie de la perception','¿Qué es la religión?','A Theory of Religion','Document and Interpretation','宗教经验的意义','Éléments de métaphysique']:
            with self.subTest(value=value):
                self.assertEqual(clean_title(value,'fallback.pdf'),value)

    def test_exact_generic_author_cleanup(self):
        for value in ['Owner','作者','someAuthor','CNKI','www.cqvip.com','Administrator','ssreader']:
            self.assertEqual(clean_author(value),'')
        for value in ['Émile Durkheim','Charles Taylor','牟宗三','Author Studies Group']:
            self.assertEqual(clean_author(value),value)


if __name__=='__main__':
    unittest.main(verbosity=2)
