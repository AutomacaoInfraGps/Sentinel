import sys
import unittest
import uuid
import zipfile
from pathlib import Path

from lxml import etree as E


SRC = Path(__file__).resolve().parents[2] / "services" / "access_review_v1" / "automation" / "src"
sys.path.insert(0, str(SRC))
from document_footer import R, W, add_generation_footer


class AccessReviewDocumentFooterTest(unittest.TestCase):
    def test_footer_matches_ad_v2_and_is_idempotent(self):
        output = Path.cwd() / f".access-review-footer-{uuid.uuid4().hex}.docx"
        try:
            with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as package:
                package.writestr("[Content_Types].xml", '''<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
                    <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
                    <Default Extension="xml" ContentType="application/xml"/>
                    <Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
                    </Types>''')
                package.writestr("_rels/.rels", f'''<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
                    <Relationship Id="rId1" Type="{R}/officeDocument" Target="word/document.xml"/>
                    </Relationships>''')
                package.writestr("word/document.xml", f'''<w:document xmlns:w="{W}" xmlns:r="{R}">
                    <w:body><w:p><w:r><w:t>Relatório</w:t></w:r></w:p><w:sectPr/></w:body>
                    </w:document>''')
                package.writestr("word/_rels/document.xml.rels", '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"/>')

            add_generation_footer(output, metadata={'responsavel': 'TESTE\\operador', 'inicio': '2025-01-02T03:04:05-03:00'})
            add_generation_footer(output, metadata={'responsavel': 'TESTE\\operador', 'inicio': '2025-01-02T03:04:05-03:00'})

            with zipfile.ZipFile(output) as package:
                footer = E.fromstring(package.read("word/footerSentinelGenerated.xml"))
                relationships = E.fromstring(package.read("word/_rels/document.xml.rels"))
                document = E.fromstring(package.read("word/document.xml"))
                types = E.fromstring(package.read("[Content_Types].xml"))
            text = "".join(footer.itertext())
            fields = [item.get(f"{{{W}}}instr") for item in footer.iter(f"{{{W}}}fldSimple")]
            footer_relationships = [
                item for item in relationships
                if item.get("Type") == R + "/footer" and item.get("Target") == "footerSentinelGenerated.xml"
            ]

            self.assertIn("Gerado por TESTE\\operador - Sentinel -", text)
            self.assertIn('02/01/2025 - 03:04', text)
            self.assertIn("Classificação: Restrita | Página ", text)
            self.assertIn("Página 1 de —", text)
            self.assertEqual(fields, ["PAGE", "NUMPAGES"])
            self.assertEqual(len(footer_relationships), 1)
            self.assertIn("Relatório", "".join(document.itertext()))
            references = list(document.iter(f"{{{W}}}footerReference"))
            self.assertEqual({item.get(f"{{{W}}}type") for item in references}, {"default", "first", "even"})
            self.assertEqual(len(references), 3)
            self.assertTrue(all(item.get(f"{{{R}}}id") == footer_relationships[0].get("Id") for item in references))
            self.assertEqual(sum(item.get("PartName") == "/word/footerSentinelGenerated.xml" for item in types), 1)
        finally:
            output.unlink(missing_ok=True)


if __name__ == "__main__":
    unittest.main()
