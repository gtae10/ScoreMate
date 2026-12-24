package kbodatalab.domain.team;

import lombok.RequiredArgsConstructor;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDate;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Optional;
import java.util.function.Predicate;

/**
 * 경기 결과(games)와 타석(plate_appearances)으로 시즌 순위와 팀 상세를 계산한다.
 * 옛 standings 테이블은 2026 한 시즌만 있어서, 모든 시즌을 같은 방식으로 보여 주려고 경기에서 직접 만든다.
 * 한 시즌이 720경기라 메모리에서 계산해도 충분하다. 계산은 DB 없이 테스트할 수 있게 static 메서드로 둔다.
 */
@Service
@RequiredArgsConstructor
@Transactional(readOnly = true)
public class TeamStatsService {

    /** 득실로 기대 승률을 낼 때 쓰는 지수 (피타고리안 기대 승률, 야구에서 흔히 쓰는 1.83). */
    static final double PYTHAG_EXP = 1.83;

    private final JdbcTemplate jdbc;

    public List<Integer> seasons() {
        return jdbc.queryForList("""
                SELECT DISTINCT season FROM games
                WHERE league = 'KBO' AND status = 'FINISHED' AND home_score IS NOT NULL ORDER BY season DESC""",
                Integer.class);
    }

    public List<StandingRow> standings(int season) {
        return standings(games(season), teams());
    }

    public Optional<TeamDetail> detail(long teamId, int season) {
        Map<Long, String> teams = teams();
        if (!teams.containsKey(teamId)) {
            return Optional.empty();
        }
        List<Game> games = games(season);
        if (games.stream().noneMatch(g -> g.involves(teamId))) {
            return Optional.empty();
        }
        return Optional.of(detail(teamId, games, teams, teamLines(season)));
    }

    private Map<Long, String> teams() {
        Map<Long, String> teams = new LinkedHashMap<>();
        jdbc.query("SELECT id, name FROM teams WHERE league = 'KBO' ORDER BY id",
                rs -> { teams.put(rs.getLong(1), rs.getString(2)); });
        return teams;
    }

    private List<Game> games(int season) {
        return jdbc.query("""
                SELECT id, game_date, home_team_id, away_team_id, home_score, away_score FROM games
                WHERE league = 'KBO' AND season = ? AND status = 'FINISHED' AND home_score IS NOT NULL
                ORDER BY game_date, doubleheader_no, id""",
                (rs, i) -> new Game(rs.getLong(1), rs.getObject(2, LocalDate.class), rs.getLong(3), rs.getLong(4),
                        rs.getInt(5), rs.getInt(6)), season);
    }

    /** 팀별 공격(그 팀 타자들의 타석)과 수비(상대 타자들의 타석) 합계. */
    private List<TeamLine> teamLines(int season) {
        String sum = """
                SUM(e.is_at_bat) ab, SUM(e.is_hit) h, SUM(e.total_bases) tb, SUM(e.code = 'home_run') hr,
                SUM(e.code = 'walk') bb, SUM(e.code = 'hit_by_pitch') hbp, SUM(e.code = 'sac_fly') sf,
                SUM(e.code = 'strikeout') so, COUNT(*) pa""";
        String from = """
                FROM plate_appearances pa JOIN games g ON g.id = pa.game_id JOIN event_types e ON e.code = pa.event_code
                WHERE g.league = 'KBO' AND g.season = ? AND g.status = 'FINISHED'""";
        List<TeamLine> lines = new ArrayList<>();
        jdbc.query("SELECT IF(pa.is_bottom, g.home_team_id, g.away_team_id) team, " + sum + " " + from + " GROUP BY team",
                rs -> { lines.add(TeamLine.of(rs.getLong(1), true, rs)); }, season);
        jdbc.query("SELECT IF(pa.is_bottom, g.away_team_id, g.home_team_id) team, " + sum + " " + from + " GROUP BY team",
                rs -> { lines.add(TeamLine.of(rs.getLong(1), false, rs)); }, season);
        return lines;
    }

    // ---------- 계산 (DB 없음) ----------

    static List<StandingRow> standings(List<Game> games, Map<Long, String> teams) {
        Map<Long, Tally> tally = new LinkedHashMap<>();
        for (Game g : games) {
            tally.computeIfAbsent(g.home(), Tally::new).add(g, g.home());
            tally.computeIfAbsent(g.away(), Tally::new).add(g, g.away());
        }
        List<Tally> sorted = tally.values().stream()
                .sorted(Comparator.comparingDouble(Tally::pct).reversed().thenComparing(t -> -t.wins)
                        .thenComparing(t -> t.team))
                .toList();
        List<StandingRow> rows = new ArrayList<>();
        Tally leader = sorted.isEmpty() ? null : sorted.get(0);
        for (int i = 0; i < sorted.size(); i++) {
            Tally t = sorted.get(i);
            // 승률이 같으면 같은 순위
            int rank = (i > 0 && sorted.get(i - 1).pct() == t.pct()) ? rows.get(i - 1).rank() : i + 1;
            double gb = ((leader.wins - t.wins) + (t.losses - leader.losses)) / 2.0;
            rows.add(new StandingRow(rank, t.team, teams.getOrDefault(t.team, "?"), t.wins, t.losses, t.draws,
                    pct3(t.pct()), gb == 0 ? "-" : String.format(Locale.ROOT, "%.1f", gb), t.streak(), t.last10(),
                    t.runsFor, t.runsAgainst, signedInt(t.runsFor - t.runsAgainst)));
        }
        return rows;
    }

    static TeamDetail detail(long teamId, List<Game> games, Map<Long, String> teams, List<TeamLine> lines) {
        List<StandingRow> table = standings(games, teams);
        StandingRow me = table.stream().filter(r -> r.teamId() == teamId).findFirst().orElseThrow();
        List<Game> mine = games.stream().filter(g -> g.involves(teamId)).toList();

        double rs = me.runsFor(), ra = me.runsAgainst();
        double pythag = Math.pow(rs, PYTHAG_EXP) / (Math.pow(rs, PYTHAG_EXP) + Math.pow(ra, PYTHAG_EXP));
        int decided = me.wins() + me.losses();
        double luck = me.wins() - pythag * decided;

        List<Split> splits = List.of(
                split("홈", mine, teamId, g -> g.home() == teamId),
                split("원정", mine, teamId, g -> g.away() == teamId),
                split("1점 차", mine, teamId, g -> Math.abs(g.homeScore() - g.awayScore()) == 1),
                split("5점 차 이상", mine, teamId, g -> Math.abs(g.homeScore() - g.awayScore()) >= 5));
        List<Split> months = new ArrayList<>();
        mine.stream().map(g -> g.date().getMonthValue()).distinct().sorted()
                .forEach(m -> months.add(split(m + "월", mine, teamId, g -> g.date().getMonthValue() == m)));

        List<HeadToHead> h2h = table.stream().filter(r -> r.teamId() != teamId).map(opp -> {
            List<Game> vs = mine.stream().filter(g -> g.involves(opp.teamId())).toList();
            Split s = split(opp.teamName(), vs, teamId, g -> true);
            return new HeadToHead(opp.teamId(), opp.teamName(), opp.rank(), s.wins(), s.losses(), s.draws(), s.pct(),
                    s.runsFor(), s.runsAgainst(), s.wins() > s.losses() ? "win" : s.wins() < s.losses() ? "lose" : "even");
        }).toList();

        List<Recent> recent = new ArrayList<>();
        for (int i = mine.size() - 1; i >= 0 && recent.size() < 10; i--) {
            Game g = mine.get(i);
            boolean home = g.home() == teamId;
            long opp = home ? g.away() : g.home();
            int f = g.scoreFor(teamId), a = g.scoreAgainst(teamId);
            recent.add(new Recent(g.id(), g.date().getMonthValue() + "월 " + g.date().getDayOfMonth() + "일",
                    (home ? "vs " : "@ ") + teams.getOrDefault(opp, "?"), f + " : " + a,
                    f > a ? "승" : f < a ? "패" : "무", f > a ? "win" : f < a ? "lose" : "even"));
        }

        return new TeamDetail(teamId, me.teamName(), me, table.size(), pct3(pythag),
                signed1(luck), luckText(luck), String.format(Locale.ROOT, "%.2f", rs / mine.size()),
                String.format(Locale.ROOT, "%.2f", ra / mine.size()), splits, months, h2h, trend(mine, teamId, teams),
                recent, ranked(lines, teamId));
    }

    static Split split(String label, List<Game> games, long teamId, Predicate<Game> filter) {
        int w = 0, l = 0, d = 0, f = 0, a = 0;
        for (Game g : games) {
            if (!filter.test(g)) {
                continue;
            }
            int sf = g.scoreFor(teamId), sa = g.scoreAgainst(teamId);
            f += sf;
            a += sa;
            if (sf > sa) w++;
            else if (sf < sa) l++;
            else d++;
        }
        return new Split(label, w, l, d, w + l == 0 ? "-" : pct3((double) w / (w + l)), f, a);
    }

    /** 부드러운 선에 쓰는 이동 평균 창 (가운데 기준 앞뒤 2경기). */
    static final int SMOOTH_WINDOW = 5;

    /**
     * 승패 마진(승 - 패) 추이를 SVG 경로로. 가로는 경기 순번, 세로는 마진.
     * 실제 값 선(raw)과, 5경기 이동 평균을 곡선으로 이은 부드러운 선(smooth)을 함께 만든다.
     * 커서·키보드 읽기용으로 경기마다 좌표와 실제 값(points)을 넘기고, 최고·최저·마지막은 글자로도 적는다.
     */
    static Trend trend(List<Game> mine, long teamId, Map<Long, String> teams) {
        List<Integer> margin = new ArrayList<>();
        int m = 0;
        margin.add(0);
        for (Game g : mine) {
            m += Integer.compare(g.scoreFor(teamId), g.scoreAgainst(teamId));
            margin.add(m);
        }
        int max = margin.stream().max(Integer::compare).orElse(0);
        int min = margin.stream().min(Integer::compare).orElse(0);
        int top = Math.max(max, 1), bottom = Math.min(min, -1);
        double w = Trend.WIDTH, h = Trend.HEIGHT, pad = 8;
        double xStep = (w - 2 * pad) / Math.max(1, margin.size() - 1);
        java.util.function.IntFunction<Double> x = i -> pad + i * xStep;
        java.util.function.DoubleUnaryOperator y = v -> pad + (top - v) * (h - 2 * pad) / (double) (top - bottom);

        StringBuilder raw = new StringBuilder();
        for (int i = 0; i < margin.size(); i++) {
            raw.append(i == 0 ? "M" : "L").append(fmt(x.apply(i))).append(' ').append(fmt(y.applyAsDouble(margin.get(i))));
        }
        // 가운데 이동 평균 (양 끝은 있는 만큼만) → Catmull-Rom 곡선을 3차 베지어로
        double[] avg = new double[margin.size()];
        int half = SMOOTH_WINDOW / 2;
        for (int i = 0; i < avg.length; i++) {
            int a = Math.max(0, i - half), b = Math.min(avg.length - 1, i + half);
            double sum = 0;
            for (int k = a; k <= b; k++) sum += margin.get(k);
            avg[i] = sum / (b - a + 1);
        }
        StringBuilder smooth = new StringBuilder("M" + fmt(x.apply(0)) + " " + fmt(y.applyAsDouble(avg[0])));
        for (int i = 0; i < avg.length - 1; i++) {
            double x0 = x.apply(Math.max(0, i - 1)), y0 = y.applyAsDouble(avg[Math.max(0, i - 1)]);
            double x1 = x.apply(i), y1 = y.applyAsDouble(avg[i]);
            double x2 = x.apply(i + 1), y2 = y.applyAsDouble(avg[i + 1]);
            double x3 = x.apply(Math.min(avg.length - 1, i + 2)), y3 = y.applyAsDouble(avg[Math.min(avg.length - 1, i + 2)]);
            smooth.append(" C").append(fmt(x1 + (x2 - x0) / 6)).append(' ').append(fmt(y1 + (y2 - y0) / 6))
                    .append(' ').append(fmt(x2 - (x3 - x1) / 6)).append(' ').append(fmt(y2 - (y3 - y1) / 6))
                    .append(' ').append(fmt(x2)).append(' ').append(fmt(y2));
        }

        List<TrendPoint> points = new ArrayList<>();
        for (int i = 0; i < mine.size(); i++) {
            Game g = mine.get(i);
            boolean home = g.home() == teamId;
            int f = g.scoreFor(teamId), a = g.scoreAgainst(teamId);
            points.add(new TrendPoint(i + 1, x.apply(i + 1), y.applyAsDouble(margin.get(i + 1)),
                    g.date().getMonthValue() + "월 " + g.date().getDayOfMonth() + "일",
                    (home ? "vs " : "@ ") + teams.getOrDefault(home ? g.away() : g.home(), "?"),
                    f + " : " + a, f > a ? "승" : f < a ? "패" : "무", signedInt(margin.get(i + 1))));
        }
        int peakAt = margin.indexOf(max), lowAt = margin.indexOf(min);
        return new Trend(raw.toString(), smooth.toString(), fmt(y.applyAsDouble(0)), fmt(y.applyAsDouble(top)),
                fmt(y.applyAsDouble(bottom)), signedInt(top), signedInt(bottom), signedInt(m), signedInt(max), peakAt,
                signedInt(min), lowAt, mine.size(), points);
    }

    /** 팀 공격·수비 지표와 10팀 중 순위. 수비는 낮을수록 좋은 지표라 순위를 반대로 센다. */
    static List<Metric> ranked(List<TeamLine> lines, long teamId) {
        List<TeamLine> off = lines.stream().filter(TeamLine::offense).toList();
        List<TeamLine> def = lines.stream().filter(l -> !l.offense()).toList();
        List<Metric> out = new ArrayList<>();
        out.add(metric("타율", off, teamId, TeamLine::avg, true, true));
        out.add(metric("출루율", off, teamId, TeamLine::obp, true, true));
        out.add(metric("장타율", off, teamId, TeamLine::slg, true, true));
        out.add(metric("홈런", off, teamId, l -> l.hr(), true, false));
        out.add(metric("피안타율", def, teamId, TeamLine::avg, false, true));
        out.add(metric("탈삼진 비율", def, teamId, TeamLine::kRate, true, false));
        out.add(metric("볼넷 허용 비율", def, teamId, TeamLine::bbRate, false, false));
        out.removeIf(java.util.Objects::isNull);
        return out;
    }

    private static Metric metric(String label, List<TeamLine> lines, long teamId,
                                 java.util.function.ToDoubleFunction<TeamLine> f, boolean higherBetter, boolean rate3) {
        TeamLine me = lines.stream().filter(l -> l.team() == teamId).findFirst().orElse(null);
        if (me == null) {
            return null;
        }
        double v = f.applyAsDouble(me);
        long better = lines.stream().filter(l -> higherBetter ? f.applyAsDouble(l) > v : f.applyAsDouble(l) < v).count();
        String text = label.endsWith("비율") ? String.format(Locale.ROOT, "%.1f%%", v * 100)
                : rate3 ? pct3(v) : String.valueOf((long) v);
        return new Metric(label, text, (int) better + 1, lines.size());
    }

    static String luckText(double luck) {
        long r = Math.round(luck);
        if (r == 0) {
            return "득실로 본 기대 승수와 거의 같습니다";
        }
        return "득실로 본 기대보다 " + Math.abs(r) + "승 " + (r > 0 ? "더 거뒀습니다 (접전에 강했거나 운이 따름)" : "덜 거뒀습니다 (접전에 약했거나 운이 없었음)");
    }

    static String pct3(double v) {
        String s = String.format(Locale.ROOT, "%.3f", v);
        return s.startsWith("0") ? s.substring(1) : s;
    }

    static String signedInt(int v) {
        return v > 0 ? "+" + v : v < 0 ? "−" + Math.abs(v) : "0";
    }

    static String signed1(double v) {
        double r = Math.round(v * 10) / 10.0;
        return (r > 0 ? "+" : r < 0 ? "−" : "") + String.format(Locale.ROOT, "%.1f", Math.abs(r));
    }

    private static String fmt(double v) {
        return String.format(Locale.ROOT, "%.1f", v);
    }

    // ---------- 자료형 ----------

    public record Game(long id, LocalDate date, long home, long away, int homeScore, int awayScore) {
        boolean involves(long team) {
            return home == team || away == team;
        }

        int scoreFor(long team) {
            return team == home ? homeScore : awayScore;
        }

        int scoreAgainst(long team) {
            return team == home ? awayScore : homeScore;
        }
    }

    private static final class Tally {
        final long team;
        int wins, losses, draws, runsFor, runsAgainst;
        final List<Character> results = new ArrayList<>();

        Tally(long team) {
            this.team = team;
        }

        void add(Game g, long me) {
            int f = g.scoreFor(me), a = g.scoreAgainst(me);
            runsFor += f;
            runsAgainst += a;
            char r = f > a ? 'W' : f < a ? 'L' : 'D';
            if (r == 'W') wins++;
            else if (r == 'L') losses++;
            else draws++;
            results.add(r);
        }

        double pct() {
            return wins + losses == 0 ? 0 : (double) wins / (wins + losses);
        }

        /** "3연승", "2연패", "1무". */
        String streak() {
            if (results.isEmpty()) {
                return "-";
            }
            char last = results.get(results.size() - 1);
            int n = 0;
            for (int i = results.size() - 1; i >= 0 && results.get(i) == last; i--) n++;
            return n + (last == 'W' ? "연승" : last == 'L' ? "연패" : "무");
        }

        /** 최근 10경기 "6승 4패" (무승부가 있으면 "5승 1무 4패"). */
        String last10() {
            List<Character> tail = results.subList(Math.max(0, results.size() - 10), results.size());
            long w = tail.stream().filter(c -> c == 'W').count(), l = tail.stream().filter(c -> c == 'L').count();
            long d = tail.size() - w - l;
            return w + "승 " + (d > 0 ? d + "무 " : "") + l + "패";
        }
    }

    public record TeamLine(long team, boolean offense, long ab, long h, long tb, long hr, long bb, long hbp, long sf,
                           long so, long pa) {
        static TeamLine of(long team, boolean offense, java.sql.ResultSet rs) throws java.sql.SQLException {
            return new TeamLine(team, offense, rs.getLong("ab"), rs.getLong("h"), rs.getLong("tb"), rs.getLong("hr"),
                    rs.getLong("bb"), rs.getLong("hbp"), rs.getLong("sf"), rs.getLong("so"), rs.getLong("pa"));
        }

        double avg() {
            return ab == 0 ? 0 : (double) h / ab;
        }

        double obp() {
            long d = ab + bb + hbp + sf;
            return d == 0 ? 0 : (double) (h + bb + hbp) / d;
        }

        double slg() {
            return ab == 0 ? 0 : (double) tb / ab;
        }

        double kRate() {
            return pa == 0 ? 0 : (double) so / pa;
        }

        double bbRate() {
            return pa == 0 ? 0 : (double) bb / pa;
        }
    }

    public record StandingRow(int rank, long teamId, String teamName, int wins, int losses, int draws, String pct,
                              String gamesBehind, String streak, String last10, int runsFor, int runsAgainst,
                              String runDiff) {
    }

    public record Split(String label, int wins, int losses, int draws, String pct, int runsFor, int runsAgainst) {
    }

    public record HeadToHead(long teamId, String teamName, int rank, int wins, int losses, int draws, String pct,
                             int runsFor, int runsAgainst, String tone) {
    }

    public record Recent(long gameId, String date, String opponent, String score, String result, String tone) {
    }

    public record Metric(String label, String value, int rank, int of) {
    }

    public record Trend(String raw, String smooth, String zeroY, String topY, String bottomY, String topLabel,
                        String bottomLabel, String last, String peak, int peakGame, String low, int lowGame, int games,
                        List<TrendPoint> points) {
        public static final int WIDTH = 720;
        public static final int HEIGHT = 200;

        public int width() {
            return WIDTH;
        }

        public int height() {
            return HEIGHT;
        }

        /** 축 글자 위치 (그래프 높이에 대한 %, 화면 크기가 바뀌어도 선과 맞게). */
        public String pct(String svgY) {
            return String.format(Locale.ROOT, "%.2f%%", Double.parseDouble(svgY) / HEIGHT * 100);
        }
    }

    /** 커서·키보드 읽기용 한 경기. x, y는 SVG 좌표. */
    public record TrendPoint(int game, double x, double y, String date, String opponent, String score, String result,
                             String margin) {
    }

    public record TeamDetail(long teamId, String teamName, StandingRow record, int teamCount, String pythagPct,
                             String luck, String luckText, String runsPerGame, String allowedPerGame,
                             List<Split> splits, List<Split> months, List<HeadToHead> headToHead, Trend trend,
                             List<Recent> recent, List<Metric> metrics) {
    }
}
