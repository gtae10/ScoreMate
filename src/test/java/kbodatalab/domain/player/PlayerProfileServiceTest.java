package kbodatalab.domain.player;

import org.junit.jupiter.api.Test;

import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

/** 선수 상세의 표시 계산 (DB 없이). */
class PlayerProfileServiceTest {

    @Test
    void 이닝과_비율_표시() {
        assertThat(PlayerProfileService.innings(7)).isEqualTo("2⅓");
        assertThat(PlayerProfileService.innings(2)).isEqualTo("⅔");
        assertThat(PlayerProfileService.innings(27)).isEqualTo("9");
        assertThat(PlayerProfileService.pct1(1, 3)).isEqualTo("33.3%");
        assertThat(PlayerProfileService.pct1(1, 0)).isEqualTo("-");
        assertThat(PlayerProfileService.koPitch("FF", "4-Seam Fastball")).isEqualTo("직구");
    }

    @Test
    void 타격_라인은_희생플라이를_출루율_분모에_넣는다() {
        // 10타석: 8타수 3안타(2루타 1), 볼넷 1, 희생플라이 1
        var s = PlayerProfileService.Slash.of("x", 10, 8, 3, 4, 1, 0, 1, 0, 2);
        assertThat(s.avg()).isEqualTo(".375");
        assertThat(s.obp()).isEqualTo(".400");   // (3 + 1) / (8 + 1 + 1)
        assertThat(s.slg()).isEqualTo(".500");
        assertThat(s.ops()).isEqualTo(".900");
        assertThat(s.kRate()).isEqualTo("20.0%");
    }

    @Test
    void 투수_시즌은_자책_구분_없이_9이닝당_실점을_낸다() {
        var p = PlayerProfileService.PitchingSeason.of(2026, 10, 100, 60, 20, 2, 8, 2, 25, 10, 400);
        assertThat(p.innings()).isEqualTo("20");
        assertThat(p.ra9()).isEqualTo("4.50");    // 10 * 27 / 60
        assertThat(p.whip()).isEqualTo("1.40");   // (20 + 8) / 20
        assertThat(p.kRate()).isEqualTo("25.0%");
    }

    @Test
    void 코스_격자는_5x5에_가운데_3x3이_존이고_표본이_적은_칸을_표시한다() {
        var g = PlayerProfileService.ZoneGrid.rates(List.of(new int[]{2, 2, 20, 8}, new int[]{0, 0, 3, 1}), "타율");
        assertThat(g.rows()).hasSize(5);
        assertThat(g.rows().get(2).get(2)).extracting("text", "inZone", "thin").containsExactly(".400", true, false);
        assertThat(g.rows().get(0).get(0)).extracting("inZone", "thin", "level").containsExactly(false, true, 0);
        assertThat(g.rows().get(1).get(1).text()).isEqualTo("-");
        assertThat(g.total()).isEqualTo(23);

        var share = PlayerProfileService.ZoneGrid.shares(List.of(new int[]{2, 2, 75, 0}, new int[]{4, 4, 25, 0}));
        assertThat(share.rows().get(2).get(2)).extracting("text", "level").containsExactly("75.0%", 4);
        assertThat(share.rows().get(4).get(4).text()).isEqualTo("25.0%");
    }

    @Test
    void 제구_지표는_실제_빼기_기대를_퍼센트포인트로_보여준다() {
        var c = PlayerProfileService.ControlSeason.of(2026, 2000, 0.470, 0.449, 12, 150);
        assertThat(c).extracting("actual", "expected", "diff", "tone").containsExactly("47.0%", "44.9%", "+2.1%p", "above");
        assertThat(PlayerProfileService.ControlSeason.of(2026, 500, 0.40, 0.43, 140, 150).diff()).isEqualTo("−3.0%p");
        assertThat(PlayerProfileService.ControlSeason.of(2026, 500, 0.445, 0.44, 70, 150).tone()).isEqualTo("even");
    }
}
