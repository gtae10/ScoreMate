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
    void 성공한_실행은_건너뛴_단계와_이유를_한_줄로_요약한다() {
        var skipped = new PipelineRunService.Step("학습", "train_win_prob", "skipped", "건너뜀", 0, null, null);
        var verify = new PipelineRunService.Step("검증", "validate_models", "skipped", "건너뜀", 0, null, null);
        var load = new PipelineRunService.Step("적재", "load_raw", "success", "성공", 1, "바뀐 시즌 없음", "3초");
        var loadNew = new PipelineRunService.Step("적재", "load_raw", "success", "성공", 1, "시즌 1개 처리", "1분 4초");

        assertThat(PipelineRunService.summary("SUCCESS", List.of(load, skipped, verify)))
                .isEqualTo("새로 들어온 데이터가 없어 학습·검증은 건너뛰고 이전 결과를 그대로 씁니다.");
        var aggregate = new PipelineRunService.Step("집계", "build_aggregates", "skipped", "건너뜀", 0, null, null);
        assertThat(PipelineRunService.summary("SUCCESS", List.of(load, aggregate)))
                .isEqualTo("새로 들어온 데이터가 없어 집계는 건너뛰고 이전 결과를 그대로 씁니다.");
        assertThat(PipelineRunService.summary("SUCCESS", List.of(loadNew))).isEqualTo("새 데이터를 반영해 모든 단계를 다시 실행했습니다.");
        assertThat(PipelineRunService.summary("SUCCESS", List.of(load))).isEqualTo("모든 단계를 실행했습니다.");
        assertThat(PipelineRunService.summary("FAILED", List.of(load, skipped))).isNull();
        assertThat(PipelineRunService.hasFinalConsonant("변환")).isTrue();
        assertThat(PipelineRunService.hasFinalConsonant("버전 확인·집계")).isFalse();
    }

    @Test
    void 기록이_없으면_빈_이력이다() {
        History h = PipelineRunService.build(List.of(), List.of(), null);
        assertThat(h.runs()).isEmpty();
        assertThat(h.lastSuccess()).isNull();
    }
}
