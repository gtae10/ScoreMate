package kbodatalab.domain.pipeline;

import lombok.RequiredArgsConstructor;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.Duration;
import java.time.LocalDateTime;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * 파이프라인 실행 이력(pipeline/orchestrate.py가 쓰는 pipeline_runs, pipeline_step_runs, V9)을 화면용으로 읽는다.
 * 읽기 전용이라 엔티티 없이 SQL로 조회한다.
 */
@Service
@RequiredArgsConstructor
@Transactional(readOnly = true)
public class PipelineRunService {

    static final Map<String, String> STEP_LABELS = Map.of(
            "check_dataset", "버전 확인", "load_raw", "적재", "build_core", "변환", "build_aggregates", "집계",
            "train_win_prob", "학습", "predictions", "예측", "validate_models", "검증", "pitch_zone", "투구 모델");

    private final JdbcTemplate jdbc;

    public History recent(int limit) {
        List<RunRow> runs = jdbc.query("""
                SELECT id, runner, trigger_by, options, status, error, started_at, finished_at
                FROM pipeline_runs ORDER BY id DESC LIMIT ?""",
                (rs, i) -> new RunRow(rs.getLong(1), rs.getString(2), rs.getString(3), rs.getString(4),
                        rs.getString(5), rs.getString(6), rs.getObject(7, LocalDateTime.class),
                        rs.getObject(8, LocalDateTime.class)), limit);
        List<StepRow> steps = runs.isEmpty() ? List.of() : jdbc.query("""
                SELECT run_id, step, status, attempts, note, started_at, finished_at
                FROM pipeline_step_runs WHERE run_id BETWEEN ? AND ? ORDER BY run_id, seq""",
                (rs, i) -> new StepRow(rs.getLong(1), rs.getString(2), rs.getString(3), rs.getInt(4),
                        rs.getString(5), rs.getObject(6, LocalDateTime.class), rs.getObject(7, LocalDateTime.class)),
                runs.get(runs.size() - 1).id(), runs.get(0).id());
        LocalDateTime lastSuccess = jdbc.query(
                "SELECT MAX(finished_at) FROM pipeline_runs WHERE status = 'SUCCESS'",
                rs -> rs.next() ? rs.getObject(1, LocalDateTime.class) : null);
        return build(runs, steps, lastSuccess);
    }

    /** DB 행을 화면용으로 묶는다 (DB 없이 테스트할 수 있게 분리). */
    static History build(List<RunRow> runs, List<StepRow> steps, LocalDateTime lastSuccess) {
        Map<Long, List<Step>> byRun = new LinkedHashMap<>();
        for (StepRow s : steps) {
            byRun.computeIfAbsent(s.runId(), k -> new ArrayList<>()).add(new Step(
                    STEP_LABELS.getOrDefault(s.step(), s.step()), s.step(), s.status().toLowerCase(),
                    statusLabel(s.status()), s.attempts(), s.note(), seconds(s.startedAt(), s.finishedAt())));
        }
        List<Run> views = runs.stream().map(r -> new Run(r.id(), r.startedAt(),
                "schedule".equals(r.trigger()) ? "예약" : "manual".equals(r.trigger()) ? "수동" : r.trigger(),
                "prefect".equals(r.runner()) ? "Prefect" : null, r.options(), r.status().toLowerCase(),
                statusLabel(r.status()), seconds(r.startedAt(), r.finishedAt()), errorLabel(r.error()),
                summary(r.status(), byRun.getOrDefault(r.id(), List.of())),
                byRun.getOrDefault(r.id(), List.of()))).toList();
        long failed = runs.stream().filter(r -> "FAILED".equals(r.status())).count();
        return new History(views, lastSuccess, (int) failed);
    }

    /**
     * 성공한 실행이 무엇을 했는지 한 줄로. 새 데이터가 없으면 뒤 단계는 일부러 건너뛰는데(증분 처리),
     * 단계 칸의 "건너뜀"만으로는 이유가 안 보여서 따로 적는다. 실패·진행 중은 null (오류 줄이 따로 있다).
     */
    static String summary(String status, List<Step> steps) {
        if (!"SUCCESS".equals(status) || steps.isEmpty()) {
            return null;
        }
        List<String> skipped = steps.stream().filter(s -> "skipped".equals(s.status())).map(Step::label).toList();
        if (!skipped.isEmpty()) {
            String names = String.join("·", skipped);
            return "새로 들어온 데이터가 없어 " + names + (hasFinalConsonant(names) ? "은" : "는")
                    + " 건너뛰고 이전 결과를 그대로 씁니다.";
        }
        boolean newData = steps.stream().anyMatch(s -> s.note() != null && s.note().matches("시즌 \\d+개 처리"));
        return newData ? "새 데이터를 반영해 모든 단계를 다시 실행했습니다." : "모든 단계를 실행했습니다.";
    }

    static boolean hasFinalConsonant(String word) {
        char c = word.charAt(word.length() - 1);
        return c >= '가' && c <= '힣' && (c - '가') % 28 != 0;
    }

    /** 실행기가 남기는 "predictions 실패"를 "예측 단계 실패"로. 그 밖의 오류(예외 메시지)는 그대로. */
    static String errorLabel(String error) {
        if (error != null && error.endsWith(" 실패")) {
            String step = error.substring(0, error.length() - 3);
            if (STEP_LABELS.containsKey(step)) {
                return STEP_LABELS.get(step) + " 단계 실패";
            }
        }
        return error;
    }

    static String statusLabel(String status) {
        return switch (status) {
            case "SUCCESS" -> "성공";
            case "FAILED" -> "실패";
            case "SKIPPED" -> "건너뜀";
            case "NOT_RUN" -> "실행 안 함";
            case "RUNNING" -> "진행 중";
            default -> status;
        };
    }

    /** "3분 1초", "55초". 끝나지 않았거나 실행하지 않은 단계는 null. */
    static String seconds(LocalDateTime start, LocalDateTime end) {
        if (start == null || end == null) {
            return null;
        }
        long s = Math.max(0, Math.round(Duration.between(start, end).toMillis() / 1000.0));
        return s >= 60 ? (s / 60) + "분 " + (s % 60) + "초" : s + "초";
    }

    record RunRow(long id, String runner, String trigger, String options, String status, String error,
                  LocalDateTime startedAt, LocalDateTime finishedAt) {
    }

    record StepRow(long runId, String step, String status, int attempts, String note,
                   LocalDateTime startedAt, LocalDateTime finishedAt) {
    }

    public record History(List<Run> runs, LocalDateTime lastSuccess, int failedCount) {
    }

    public record Run(long id, LocalDateTime startedAt, String trigger, String runner, String options,
                      String status, String statusLabel, String duration, String error, String summary,
                      List<Step> steps) {
    }

    public record Step(String label, String name, String status, String statusLabel, int attempts, String note,
                       String duration) {
    }
}
