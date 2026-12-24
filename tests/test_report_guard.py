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

    def test_a_stock_is_not_given_a_previous_day(self):
        self.assertEqual(
            rg.plain_direction("• 레이져테크(-3.44%)는 니케이 225 하락 흐름 속 반락 마감, 디스코(-2.59%)도 약세"),
            "• 레이져테크(-3.44%)는 니케이 225 하락 흐름 속 하락 마감, 디스코(-2.59%)도 약세",
        )
        self.assertEqual(rg.plain_direction("• 넷이즈(+5.14%) 속등"), "• 넷이즈(+5.14%) 상승")
        for text in ("- 항셍지수(+1.63%) 반등 마감", "• 니케이 225(-1.34%) 속락", "• 넷이즈(+5.14%) 동반 상승하며 지수 반등 주도",
                     "• 코스피 5,223.44(+0.97%) 반등", "• 삼성전자(+1.06%), 외국인 매수에 증시 반등"):
            self.assertEqual(rg.plain_direction(text), text)

    def test_a_move_under_one_percent_is_not_explained(self):
        for text, fixed in (
            ("• 파두(+1.48%)는 공급계약(472억원) 공시 영향으로 상승, SK하이닉스(+0.08%)는 AI·반도체 펀드 13.4조원 출자 결정 공시 영향으로 강보합 마감",
             "• 파두(+1.48%)는 공급계약(472억원) 공시 영향으로 상승, SK하이닉스(+0.08%)는 강보합 마감"),
            ("• 어드반테스트(+0.26%)는 전일 미국 엔비디아 주가 상승 영향으로 상승. 이비덴(+1.64%) 강세",
             "• 어드반테스트(+0.26%)는 상승. 이비덴(+1.64%) 강세"),
        ):
            self.assertEqual(rg.drop_forced_reasons(text), fixed)
        for text in ("• 코스닥(-0.45%)은 기관(-501억원) 매도 영향으로 하락 마감", "• 니케이 225(+0.70%)는 휴전 연장에 힘입어 상승",
                     "• GS건설(+2.34%)은 공급계약 공시 영향으로 상승", "• 텐센트(-0.44%)는 하락. 알리바바(+3.10%)는 실적 영향으로 상승"):
            self.assertEqual(rg.drop_forced_reasons(text), text)

    def test_every_review_is_told_not_to_force_a_reason(self):
        for region, context in (("korea", "[한국]"), ("us", "[미국]"), ("other", "[그외: 국가별 시장]\n[일본]")):
            self.assertIn("이유를 억지로 찾지 마세요", build_prompt(context, region))

    def test_star_50_is_shanghai_and_chinext_is_shenzhen(self):
        text = "[중국]\n• 상해 시장은 과창50 약세\n• 심천 시장은 창업판과 과창50 지수가 2% 넘게 하락"
        fixed = rg.name_the_exchange(text)
        self.assertIn("• 상해 시장은 과창50 약세", fixed)
        self.assertIn("• 심천 시장은 창업판과 상해 과창50 지수가", fixed)
        self.assertEqual(rg.name_the_exchange(fixed), fixed)

    def test_prompt_no_longer_suggests_an_invented_view(self):
        prompt = build_prompt("[한국]\n<telegram:한국>\n- x", "korea")
        self.assertNotIn('"~를 배경으로 보는 해석"처럼', prompt)
        self.assertIn("[주가 언급 없는 소식]", prompt)


if __name__ == "__main__":
    unittest.main()
