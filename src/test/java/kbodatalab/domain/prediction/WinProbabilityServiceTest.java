package kbodatalab.domain.prediction;

import kbodatalab.domain.prediction.WinProbabilityService.PaPoint;
import kbodatalab.domain.prediction.WinProbabilityService.WinProbChart;
import org.junit.jupiter.api.Test;

import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

/** 차트 좌표와 결정적 장면 계산 (DB 없이). */
class WinProbabilityServiceTest {

    private static PaPoint pa(int no, int inning, boolean bottom, double prob, String event) {
        return new PaPoint(no, inning, bottom, prob, event, "타자" + no, 0, 0);
    }

    private final List<PaPoint> game = List.of(
            pa(1, 1, false, 0.52, "삼진"),
            pa(2, 1, true, 0.50, "홈런"),     // 다음 타석에서 0.62로 → +12
            pa(3, 2, false, 0.62, "볼넷"),
            pa(4, 2, true, 0.55, "단타"));    // 마지막 타석 뒤 경기 결과(홈 패) 0.0 → -55

    @Test
    void 마지막_점은_경기_결과이고_결정적_장면은_가장_크게_움직인_타석이다() {
        WinProbChart chart = WinProbabilityService.build(game, 0.57, 0.0);

        assertThat(chart.linePath()).startsWith("M0.0,").endsWith("L720.0," + chart.bottomY());
        assertThat(chart.key().batter()).isEqualTo("타자4");
        assertThat(chart.key().inning()).isEqualTo("2회말");
        assertThat(chart.key().fromPct()).isEqualTo(55);
        assertThat(chart.key().toPct()).isZero();
        assertThat(chart.key().upForHome()).isFalse();
        assertThat(chart.pregameHomePct()).isEqualTo(57);
    }

    @Test
    void 이닝_눈금은_초_시작에_두고_번호는_구간_가운데에_둔다() {
        WinProbChart chart = WinProbabilityService.build(game, null, 1.0);

        // 점 5개(타석 4 + 결과 1) → 간격 180. 1회 0~360, 2회 360~720
        assertThat(chart.ticks()).extracting(WinProbabilityService.InningTick::inning).containsExactly(1, 2);
        assertThat(chart.ticks()).extracting(WinProbabilityService.InningTick::x).containsExactly("0.0", "360.0");
        assertThat(chart.ticks()).extracting(WinProbabilityService.InningTick::labelX).containsExactly("180.0", "540.0");
        assertThat(chart.pregameHomePct()).isNull();
    }

    @Test
    void 확률은_위가_홈_100퍼센트_아래가_0퍼센트다() {
        assertThat(WinProbabilityService.y(1.0)).isEqualTo(WinProbabilityService.PAD_TOP);
        assertThat(WinProbabilityService.y(0.0))
                .isEqualTo(WinProbabilityService.HEIGHT - WinProbabilityService.PAD_BOTTOM);
        assertThat(WinProbabilityService.pct(1.2)).isEqualTo(100);
    }
}
