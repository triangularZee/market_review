import unittest

from gemini_reporter import build_prompt
from modules import report_guard as rg

ASIA = "[그외: 국가별 시장]\n[일본]\n- 三菱重 防衛\n[대만]\n- 資安、低軌衛星等3族群領漲\n<news:대만:현지매체>\n- 機器人"


class ReportGuardTest(unittest.TestCase):
    def test_internal_words_leave_the_sentence_readable(self):
        line = "• 반도체·전자부품·화학주는 이유 기사 없이 동반 약세. 이비덴(-5.28%) 하락"
        self.assertEqual(
            rg.drop_internal_wording(line), "• 반도체·전자부품·화학주는 동반 약세. 이비덴(-5.28%) 하락"
        )
        self.assertEqual(rg.drop_internal_wording("• 뚜렷한 이유 기사를 찾지 못한 가운데 화학주 약세"), "• 화학주 약세")

    def test_other_labels_drop_only_their_sentence(self):
        self.assertEqual(rg.drop_internal_wording("• 화학주 약세. 원인 후보 부재"), "• 화학주 약세")
        self.assertEqual(rg.drop_internal_wording("가\n• 원자료 미제공\n나"), "가\n나")

    def test_normal_text_is_untouched(self):
        text = "<한 줄 평>\n- 호재성 재료에 힘입어 원자재주 상승\n주요 지수:\n• 코스피 5,173.41(-2.21%)"
        self.assertEqual(rg.check(text, "x"), text)

    def test_sector_nobody_reported_leaves_the_list(self):
        report = "[대만]\n• 그 밖의 업종: 섬유(+0.55%) 상승. 보안·저궤도 위성·방산 관련주는 강세 마감"
        self.assertEqual(
            rg.check(report, ASIA),
            "[대만]\n• 그 밖의 업종: 섬유(+0.55%) 상승. 보안·저궤도 위성 관련주는 강세 마감",
        )
        self.assertEqual(rg.check("[대만]\n• 방산·보안 관련주 강세", ASIA), "[대만]\n• 보안 관련주 강세")

    def test_sector_is_checked_against_its_own_country(self):
        self.assertIn("방산", rg.check("[일본]\n• 방산 관련주 강세", ASIA))
        self.assertEqual(rg.check("[대만]\n• 방산 관련주 강세", ASIA), "[대만]")

    def test_sentence_with_a_stock_change_is_kept(self):
        text = "[대만]\n• 방산 업체 AIDC(+3.10%) 상승"
        self.assertEqual(rg.check(text, ASIA), text)

    def test_korea_uses_the_whole_material(self):
        text = "26.12.22 한국 마감시황\n• 방산주는 현대로템(+2.14%) 등 상승"
        self.assertEqual(rg.check(text, "[한국]\n- 자동차·방산은 '강세'"), text)

    def test_prompt_no_longer_suggests_an_invented_view(self):
        prompt = build_prompt("[한국]\n<telegram:한국>\n- x", "korea")
        self.assertNotIn('"~를 배경으로 보는 해석"처럼', prompt)
        self.assertIn("[주가 언급 없는 소식]", prompt)


if __name__ == "__main__":
    unittest.main()
