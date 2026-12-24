package kbodatalab.domain.pipeline;

import kbodatalab.domain.pipeline.PipelineRunService.History;
import kbodatalab.domain.pipeline.PipelineRunService.RunRow;
import kbodatalab.domain.pipeline.PipelineRunService.StepRow;
import org.junit.jupiter.api.Test;

import java.time.LocalDateTime;
import java.util.List;

import static org.assertj.core.api.Assertions.assertThat;

/** 실행 이력을 화면용으로 묶기 (DB 없이). */
class PipelineRunServiceTest {

    private static final LocalDateTime T = LocalDateTime.of(2026, 12, 28, 6, 0, 0);

    @Test
    void 실행마다_단계를_순서대로_붙이고_상태와_시간을_한국어로_바꾼다() {
        List<RunRow> runs = List.of(
                new RunRow(2, "orchestrate", "schedule", null, "FAILED", "predictions 실패", T, T.plusSeconds(181)),
                new RunRow(1, "prefect", "manual", "--force", "SUCCESS", null, T.minusDays(7), T.minusDays(7).plusSeconds(9)));
        List<StepRow> steps = List.of(
                new StepRow(1, "load_raw", "SUCCESS", 1, "바뀐 시즌 없음", T.minusDays(7), T.minusDays(7).plusSeconds(3)),
                new StepRow(2, "load_raw", "SUCCESS", 2, "시즌 1개 처리", T, T.plusSeconds(64)),
                new StepRow(2, "predictions", "FAILED", 1, "종료 코드 1", T.plusSeconds(64), T.plusSeconds(181)),
                new StepRow(2, "validate_models", "NOT_RUN", 0, "앞 단계(predictions) 실패", null, null));

        History h = PipelineRunService.build(runs, steps, T.minusDays(7));

        assertThat(h.failedCount()).isEqualTo(1);
        var failed = h.runs().get(0);
        assertThat(failed.trigger()).isEqualTo("예약");
        assertThat(failed.runner()).isNull();
        assertThat(failed.statusLabel()).isEqualTo("실패");
        assertThat(failed.duration()).isEqualTo("3분 1초");
        assertThat(failed.error()).isEqualTo("예측 단계 실패");
        assertThat(PipelineRunService.errorLabel("OperationalError: lost connection")).isEqualTo("OperationalError: lost connection");
        assertThat(failed.steps()).extracting(PipelineRunService.Step::label).containsExactly("적재", "예측", "검증");
        assertThat(failed.steps()).extracting(PipelineRunService.Step::statusLabel)
                .containsExactly("성공", "실패", "실행 안 함");
        assertThat(failed.steps().get(2).duration()).isNull();
        assertThat(h.runs().get(1).runner()).isEqualTo("Prefect");
        assertThat(h.runs().get(1).duration()).isEqualTo("9초");
    }

    @Test
    void 기록이_없으면_빈_이력이다() {
        History h = PipelineRunService.build(List.of(), List.of(), null);
        assertThat(h.runs()).isEmpty();
        assertThat(h.lastSuccess()).isNull();
    }
}
