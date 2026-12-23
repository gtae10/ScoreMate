package kbodatalab.domain.prediction;

import lombok.RequiredArgsConstructor;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.util.ArrayList;
import java.util.List;
import java.util.Optional;

/**
 * 파이프라인(pipeline/predictions.py)이 저장한 모델 예측을 읽어 경기 상세 화면용 차트로 만든다.
 * 읽기 전용이라 엔티티 없이 SQL로 조회한다. 모델이 여러 버전이면 가장 최근 버전을 쓴다.
 */
@Service
@RequiredArgsConstructor
@Transactional(readOnly = true)
public class WinProbabilityService {

    static final int WIDTH = 720;
    static final int HEIGHT = 220;
    static final int PAD_TOP = 12;
    static final int PAD_BOTTOM = 26;

    private static final String LATEST = """
            (SELECT id FROM model_versions WHERE kind = ? ORDER BY created_at DESC, id DESC LIMIT 1)""";

    private static final String LATEST_NAMED = """
            (SELECT id FROM model_versions WHERE kind = 'PREGAME' AND name = ? ORDER BY created_at DESC, id DESC LIMIT 1)""";

    private final JdbcTemplate jdbc;

    /** 경기 전 예측: 최신 경기 전 모델(Elo + 선발)의 값, 팀 전력(Elo)만 본 값, 양 팀 선발 투수. */
    public Optional<Pregame> pregameFor(long gameId) {
        List<Double> model = jdbc.queryForList(
                "SELECT home_win_prob FROM game_predictions WHERE game_id = ? AND model_version_id = " + LATEST,
                Double.class, gameId, "PREGAME");
        if (model.isEmpty()) {
            return Optional.empty();
        }
        List<Double> elo = jdbc.queryForList(
                "SELECT home_win_prob FROM game_predictions WHERE game_id = ? AND model_version_id = " + LATEST_NAMED,
                Double.class, gameId, "elo");
        Starter home = null;
        Starter away = null;
        for (Object[] r : jdbc.query("""
                SELECT side, pitcher_name, prior_pa, k_rate, bb_rate, rest_days FROM game_starters WHERE game_id = ?""",
                (rs, i) -> new Object[]{rs.getString(1), new Starter(rs.getString(2), rs.getInt(3),
                        pctOrNull(rs.getObject(4)), pctOrNull(rs.getObject(5)), rs.getInt(6))}, gameId)) {
            if ("HOME".equals(r[0])) {
                home = (Starter) r[1];
            } else {
                away = (Starter) r[1];
            }
        }
        Integer eloPct = elo.isEmpty() ? null : pct(elo.get(0));
        int modelPct = pct(model.get(0));
        return Optional.of(new Pregame(modelPct, eloPct, eloPct == null ? null : modelPct - eloPct, home, away));
    }

    private static Integer pctOrNull(Object rate) {
        return rate == null ? null : pct(((Number) rate).doubleValue());
    }

    public Optional<WinProbChart> chartFor(long gameId) {
        List<PaPoint> pas = jdbc.query("""
                SELECT pa.pa_no, pa.inning, pa.is_bottom, w.home_win_prob, e.name_ko, p.name,
                       pa.home_score_before, pa.away_score_before
                FROM pa_win_probs w
                JOIN plate_appearances pa ON pa.game_id = w.game_id AND pa.pa_no = w.pa_no
                LEFT JOIN event_types e ON e.code = pa.event_code
                LEFT JOIN people p ON p.id = pa.batter_id
                WHERE w.game_id = ? AND w.model_version_id = """ + LATEST + """
                 ORDER BY pa.pa_no""",
                (rs, i) -> new PaPoint(rs.getInt(1), rs.getInt(2), rs.getBoolean(3), rs.getDouble(4),
                        rs.getString(5), rs.getString(6), rs.getInt(7), rs.getInt(8)),
                gameId, "INGAME");
        if (pas.isEmpty()) {
            return Optional.empty();
        }
        List<Double> pregame = jdbc.queryForList(
                "SELECT home_win_prob FROM game_predictions WHERE game_id = ? AND model_version_id = " + LATEST,
                Double.class, gameId, "PREGAME");
        List<Integer> finals = jdbc.query("SELECT home_score, away_score FROM games WHERE id = ?",
                (rs, i) -> Integer.compare(rs.getInt(1), rs.getInt(2)), gameId);
        double end = finals.isEmpty() ? pas.get(pas.size() - 1).prob() : finals.get(0) > 0 ? 1 : finals.get(0) < 0 ? 0 : 0.5;
        return Optional.of(build(pas, pregame.isEmpty() ? null : pregame.get(0), end));
    }

    /** 타석 순서대로 x를 같은 간격으로 두고, 마지막에 경기 결과(1/0/0.5) 점을 하나 더한다. */
    static WinProbChart build(List<PaPoint> pas, Double pregame, double end) {
        int n = pas.size() + 1;
        double step = (double) WIDTH / (n - 1);
        StringBuilder line = new StringBuilder();
        List<double[]> starts = new ArrayList<>();  // [이닝, 시작 x]
        for (int i = 0; i < n; i++) {
            double prob = i < pas.size() ? pas.get(i).prob() : end;
            line.append(i == 0 ? "M" : " L").append(fmt(i * step)).append(',').append(fmt(y(prob)));
            if (i < pas.size() && !pas.get(i).bottom() && (i == 0 || pas.get(i - 1).inning() != pas.get(i).inning())) {
                starts.add(new double[]{pas.get(i).inning(), i * step});
            }
        }
        // 이닝 번호는 그 이닝 구간의 가운데에 둔다 (첫 이닝 번호가 왼쪽 끝에서 잘리지 않게)
        List<InningTick> ticks = new ArrayList<>();
        for (int i = 0; i < starts.size(); i++) {
            double x = starts.get(i)[1];
            double next = i + 1 < starts.size() ? starts.get(i + 1)[1] : WIDTH;
            ticks.add(new InningTick((int) starts.get(i)[0], fmt(x), fmt((x + next) / 2)));
        }
        String mid = fmt(y(0.5));
        String area = line + " L" + fmt(WIDTH) + ',' + mid + " L0," + mid + " Z";

        // 결정적 장면: 그 타석 전후로 승리 확률이 가장 크게 움직인 타석
        int best = 0;
        double bestSwing = 0;
        for (int i = 0; i < pas.size(); i++) {
            double after = i + 1 < pas.size() ? pas.get(i + 1).prob() : end;
            double swing = after - pas.get(i).prob();
            if (Math.abs(swing) > Math.abs(bestSwing)) {
                best = i;
                bestSwing = swing;
            }
        }
        PaPoint k = pas.get(best);
        KeyMoment key = new KeyMoment(k.inning() + "회" + (k.bottom() ? "말" : "초"),
                k.batter() == null ? "타자 미상" : k.batter(), k.event() == null ? "주루 플레이" : k.event(),
                pct(k.prob()), pct(k.prob() + bestSwing), bestSwing > 0,
                fmt((best + 1) * step), fmt(y(k.prob() + bestSwing)));
        Labels labels = new Labels(fmt(y(1) + 14), fmt(y(0) - 6), fmt(y(0.5) - 5), fmt(WIDTH - 6), fmt(HEIGHT - 8));
        return new WinProbChart(WIDTH, HEIGHT, line.toString(), area, mid, fmt(y(1)), fmt(y(0)),
                ticks, key, labels, pregame == null ? null : pct(pregame), pct(pas.get(0).prob()));
    }

    static double y(double prob) {
        return PAD_TOP + (1 - prob) * (HEIGHT - PAD_TOP - PAD_BOTTOM);
    }

    static int pct(double prob) {
        return (int) Math.round(Math.max(0, Math.min(1, prob)) * 100);
    }

    private static String fmt(double v) {
        return String.format(java.util.Locale.ROOT, "%.1f", v);
    }

    record PaPoint(int paNo, int inning, boolean bottom, double prob, String event, String batter,
                   int homeBefore, int awayBefore) {
    }

    public record InningTick(int inning, String x, String labelX) {
    }

    /** upForHome: 이 장면으로 홈팀 승리 확률이 올랐는지 */
    public record KeyMoment(String inning, String batter, String event, int fromPct, int toPct,
                            boolean upForHome, String x, String y) {
    }

    /** SVG 글자 위치 (템플릿에서 계산하지 않도록 미리 정한다) */
    public record Labels(String homeY, String awayY, String midY, String rightX, String tickY) {
    }

    /** rest: 직전 선발 등판 후 지난 날 (15는 15일 이상 또는 데이터 안 첫 선발) */
    public record Starter(String name, int priorPa, Integer kPct, Integer bbPct, int restDays) {
    }

    /** starterEffectPct: 선발 정보로 홈팀 승리 확률이 바뀐 폭 (%p) */
    public record Pregame(int homePct, Integer teamOnlyHomePct, Integer starterEffectPct, Starter home, Starter away) {
    }

    public record WinProbChart(int width, int height, String linePath, String areaPath, String midY,
                               String topY, String bottomY, List<InningTick> ticks, KeyMoment key,
                               Labels labels, Integer pregameHomePct, int firstPaHomePct) {
    }
}
