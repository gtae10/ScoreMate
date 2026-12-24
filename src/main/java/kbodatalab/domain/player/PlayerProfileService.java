package kbodatalab.domain.player;

import lombok.RequiredArgsConstructor;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDate;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Optional;

/**
 * 공개 데이터셋 선수(people) 기준 검색과 상세. 옛 players 테이블(크롤러용)은 비어 있어서 쓰지 않는다.
 * 시즌 기록은 집계 테이블(season_batting, season_pitching), 상황별·구종별·코스별은 타석·투구에서 바로 계산한다.
 */
@Service
@RequiredArgsConstructor
@Transactional(readOnly = true)
public class PlayerProfileService {

    /** 홈플레이트 절반 폭(ft). 17인치 / 2 = 0.708ft에 공 반지름(약 0.12ft)을 더해 스트라이크 판정 폭으로 쓴다. */
    static final double HALF_PLATE = 0.83;
    /** 존 칸 최소 표본. 이보다 적으면 값을 흐리게 보여 준다. */
    static final int MIN_SAMPLE = 10;

    private final JdbcTemplate jdbc;

    public List<SearchResult> search(String q) {
        Map<Long, SearchResult> out = new LinkedHashMap<>();
        jdbc.query("""
                SELECT p.id, p.name, w.season, w.role, t.name, w.pa
                FROM people p JOIN season_wpa w ON w.person_id = p.id LEFT JOIN teams t ON t.id = w.team_id
                WHERE p.name LIKE CONCAT('%', ?, '%')
                ORDER BY p.name, p.id, w.season DESC, w.pa DESC""", rs -> {
            long id = rs.getLong(1);
            SearchResult prev = out.get(id);
            String role = "BATTER".equals(rs.getString(4)) ? "타자" : "투수";
            if (prev == null) {
                out.put(id, new SearchResult(id, rs.getString(2), rs.getString(5), rs.getInt(3), role));
            } else if (prev.season() == rs.getInt(3) && !prev.role().contains(role)) {
                out.put(id, new SearchResult(id, prev.name(), prev.teamName(), prev.season(), prev.role() + "·" + role));
            }
        }, q.trim());
        return out.values().stream().limit(50).toList();
    }

    public Optional<Profile> profile(long personId, Integer season) {
        String name = jdbc.query("SELECT name FROM people WHERE id = ?", rs -> rs.next() ? rs.getString(1) : null, personId);
        if (name == null) {
            return Optional.empty();
        }
        List<BattingSeason> batting = jdbc.query("""
                SELECT season, games, pa, ab, h, doubles, triples, hr, bb, hbp, so, sf
                FROM season_batting WHERE batter_id = ? ORDER BY season""",
                (rs, i) -> BattingSeason.of(rs.getInt(1), rs.getInt(2), rs.getInt(3), rs.getInt(4), rs.getInt(5),
                        rs.getInt(6), rs.getInt(7), rs.getInt(8), rs.getInt(9), rs.getInt(10), rs.getInt(11),
                        rs.getInt(12)), personId);
        List<PitchingSeason> pitching = jdbc.query("""
                SELECT season, games, bf, outs, h, hr, bb, hbp, so, runs, pitches
                FROM season_pitching WHERE pitcher_id = ? ORDER BY season""",
                (rs, i) -> PitchingSeason.of(rs.getInt(1), rs.getInt(2), rs.getInt(3), rs.getInt(4), rs.getInt(5),
                        rs.getInt(6), rs.getInt(7), rs.getInt(8), rs.getInt(9), rs.getInt(10), rs.getInt(11)), personId);
        List<Integer> seasons = new ArrayList<>();
        batting.forEach(b -> { if (!seasons.contains(b.season())) seasons.add(b.season()); });
        pitching.forEach(p -> { if (!seasons.contains(p.season())) seasons.add(p.season()); });
        seasons.sort((a, b) -> b - a);
        if (seasons.isEmpty()) {
            return Optional.empty();
        }
        int target = (season != null && seasons.contains(season)) ? season : seasons.get(0);
        BattingSeason bat = batting.stream().filter(b -> b.season() == target).findFirst().orElse(null);
        PitchingSeason pit = pitching.stream().filter(p -> p.season() == target).findFirst().orElse(null);
        // 둘 다 있으면(드묾) 더 많이 나온 쪽을 주 역할로
        boolean pitcherFirst = pit != null && (bat == null || pit.bf() > bat.pa());

        List<Wpa> wpa = jdbc.query("""
                SELECT w.role, w.wpa, w.pa, t.id, t.name, w.best_game_id, w.best_wpa, g.game_date, pa.inning, pa.is_bottom, e.name_ko
                FROM season_wpa w LEFT JOIN teams t ON t.id = w.team_id
                LEFT JOIN games g ON g.id = w.best_game_id
                LEFT JOIN plate_appearances pa ON pa.game_id = w.best_game_id AND pa.pa_no = w.best_pa_no
                LEFT JOIN event_types e ON e.code = pa.event_code
                WHERE w.person_id = ? AND w.season = ? ORDER BY w.pa DESC""",
                (rs, i) -> new Wpa("BATTER".equals(rs.getString(1)) ? "타자" : "투수", signed2(rs.getDouble(2)),
                        rs.getInt(3), (Long) rs.getObject(4, Long.class), rs.getString(5),
                        (Long) rs.getObject(6, Long.class), moment(rs.getObject(8, LocalDate.class),
                        (Integer) rs.getObject(9, Integer.class), rs.getBoolean(10), rs.getString(11)),
                        pointText(rs.getDouble(7))), personId, target);
        String teamName = wpa.isEmpty() ? null : wpa.get(0).teamName();
        Long teamId = wpa.isEmpty() ? null : wpa.get(0).teamId();

        BatterDetail batterDetail = bat == null ? null : new BatterDetail(bat, batting,
                batterSituations(personId, target), batterPitchTypes(personId, target), batterZones(personId, target),
                batterGames(personId, target));
        PitcherDetail pitcherDetail = pit == null ? null : new PitcherDetail(pit, pitching,
                pitcherArsenal(personId, target), pitcherSplits(personId, target), pitcherZones(personId, target),
                pitcherGames(personId, target), control(personId, target));
        Map<Long, String> teamNames = new LinkedHashMap<>();
        jdbc.query("SELECT id, name FROM teams", rs -> { teamNames.put(rs.getLong(1), rs.getString(2)); });
        return Optional.of(new Profile(personId, name, teamId, teamName, seasons, target, pitcherFirst,
                batterDetail, pitcherDetail, wpa, teamNames));
    }

    // ---------- 타자 ----------

    private static final String SLASH = """
            SUM(e.is_at_bat) ab, SUM(e.is_hit) h, SUM(e.total_bases) tb, SUM(e.code = 'walk') bb,
            SUM(e.code = 'hit_by_pitch') hbp, SUM(e.code = 'sac_fly') sf, SUM(e.code = 'home_run') hr,
            SUM(e.code = 'strikeout') so, COUNT(*) pa""";

    private List<Slash> batterSituations(long id, int season) {
        return jdbc.query("SELECT sit, " + SLASH + " " + """
                 FROM (SELECT pa.event_code,
                         CASE WHEN pa.runner_2b_id IS NOT NULL OR pa.runner_3b_id IS NOT NULL THEN 3
                              WHEN pa.runner_1b_id IS NOT NULL THEN 2 ELSE 1 END sit
                       FROM plate_appearances pa JOIN games g ON g.id = pa.game_id
                       WHERE pa.batter_id = ? AND g.season = ?
                       UNION ALL
                       SELECT pa.event_code, 4 FROM plate_appearances pa JOIN games g ON g.id = pa.game_id
                       WHERE pa.batter_id = ? AND g.season = ? AND pa.inning >= 7
                         AND ABS(pa.home_score_before - pa.away_score_before) <= 2) x
                 JOIN event_types e ON e.code = x.event_code GROUP BY sit ORDER BY sit""",
                (rs, i) -> Slash.of(switch (rs.getInt(1)) {
                    case 1 -> "주자 없음";
                    case 2 -> "1루에만 주자";
                    case 3 -> "득점권 (2·3루)";
                    default -> "7회 이후 2점 차 이내";
                }, rs), id, season, id, season);
    }

    private List<PitchTypeLine> batterPitchTypes(long id, int season) {
        return jdbc.query("""
                SELECT t.code, t.name_en, COUNT(*) n, SUM(r.is_swing) sw, SUM(p.result_code IN ('S', 'V')) wh,
                       SUM(e.is_at_bat AND p.pitch_no = last.mx) ab, SUM(e.is_hit AND p.pitch_no = last.mx) h
                FROM pitches p JOIN games g ON g.id = p.game_id
                JOIN pitch_types t ON t.code = p.pitch_type
                LEFT JOIN pitch_results r ON r.code = p.result_code
                JOIN plate_appearances pa ON pa.game_id = p.game_id AND pa.pa_no = p.pa_no
                LEFT JOIN event_types e ON e.code = pa.event_code
                JOIN (SELECT game_id, pa_no, MAX(pitch_no) mx FROM pitches WHERE batter_id = ? GROUP BY game_id, pa_no) last
                  ON last.game_id = p.game_id AND last.pa_no = p.pa_no
                WHERE p.batter_id = ? AND g.season = ?
                GROUP BY t.code, t.name_en ORDER BY n DESC""",
                (rs, i) -> new PitchTypeLine(rs.getString(1), koPitch(rs.getString(1), rs.getString(2)), rs.getInt(3),
                        null, null, pct1(rs.getInt(4), rs.getInt(3)), pct1(rs.getInt(5), rs.getInt(4)),
                        rs.getInt(6) == 0 ? "-" : rate3((double) rs.getInt(7) / rs.getInt(6)), rs.getInt(6)),
                id, id, season);
    }

    /** 타석이 끝난 공의 위치별 타율 (타수가 된 타석만). */
    private ZoneGrid batterZones(long id, int season) {
        List<int[]> cells = jdbc.query("SELECT " + ZONE_COLS + """
                , SUM(e.is_at_bat) ab, SUM(e.is_hit) h
                FROM pitches p JOIN games g ON g.id = p.game_id
                JOIN plate_appearances pa ON pa.game_id = p.game_id AND pa.pa_no = p.pa_no
                JOIN event_types e ON e.code = pa.event_code
                JOIN (SELECT game_id, pa_no, MAX(pitch_no) mx FROM pitches WHERE batter_id = ? GROUP BY game_id, pa_no) last
                  ON last.game_id = p.game_id AND last.pa_no = p.pa_no AND last.mx = p.pitch_no
                WHERE p.batter_id = ? AND g.season = ? AND p.plate_x IS NOT NULL AND p.sz_top > p.sz_bot
                GROUP BY zc, zr""",
                (rs, i) -> new int[]{rs.getInt(1), rs.getInt(2), rs.getInt(3), rs.getInt(4)}, id, id, season);
        return ZoneGrid.rates(cells, "타율");
    }

    private List<GameLine> batterGames(long id, int season) {
        return jdbc.query("""
                SELECT g.id, g.game_date, IF(MAX(pa.is_bottom), g.away_team_id, g.home_team_id) opp, MAX(pa.is_bottom) home,
                       SUM(e.is_at_bat), SUM(e.is_hit), SUM(e.code = 'home_run'), SUM(e.code IN ('walk', 'hit_by_pitch')),
                       SUM(e.code = 'strikeout')
                FROM plate_appearances pa JOIN games g ON g.id = pa.game_id JOIN event_types e ON e.code = pa.event_code
                WHERE pa.batter_id = ? AND g.season = ?
                GROUP BY g.id, g.game_date, g.away_team_id, g.home_team_id ORDER BY g.game_date DESC, g.id DESC LIMIT 10""",
                (rs, i) -> new GameLine(rs.getLong(1), date(rs.getObject(2, LocalDate.class)), rs.getLong(3),
                        rs.getBoolean(4), rs.getInt(5) + "타수 " + rs.getInt(6) + "안타"
                        + (rs.getInt(7) > 0 ? " · 홈런 " + rs.getInt(7) : "")
                        + (rs.getInt(8) > 0 ? " · 볼넷 " + rs.getInt(8) : "")
                        + (rs.getInt(9) > 0 ? " · 삼진 " + rs.getInt(9) : ""), null), id, season);
    }

    // ---------- 투수 ----------

    private List<PitchTypeLine> pitcherArsenal(long id, int season) {
        List<PitchTypeLine> raw = jdbc.query("""
                SELECT t.code, t.name_en, COUNT(*) n, AVG(p.release_speed_kmh) v, MAX(p.release_speed_kmh) vmax,
                       SUM(r.is_swing) sw, SUM(p.result_code IN ('S', 'V')) wh,
                       SUM(p.plate_x IS NOT NULL AND ABS(p.plate_x) <= ? AND p.plate_z BETWEEN p.sz_bot AND p.sz_top) zone,
                       SUM(p.plate_x IS NOT NULL) located
                FROM pitches p JOIN games g ON g.id = p.game_id
                JOIN pitch_types t ON t.code = p.pitch_type
                LEFT JOIN pitch_results r ON r.code = p.result_code
                WHERE p.pitcher_id = ? AND g.season = ?
                GROUP BY t.code, t.name_en ORDER BY n DESC""",
                (rs, i) -> new PitchTypeLine(rs.getString(1), koPitch(rs.getString(1), rs.getString(2)), rs.getInt(3),
                        rs.getObject(4) == null ? "-" : String.format(Locale.ROOT, "%.1f", rs.getDouble(4)),
                        rs.getObject(5) == null ? "-" : String.valueOf(rs.getInt(5)),
                        pct1(rs.getInt(6), rs.getInt(3)), pct1(rs.getInt(7), rs.getInt(6)),
                        pct1(rs.getInt(8), rs.getInt(9)), 0),
                HALF_PLATE, id, season);
        int total = raw.stream().mapToInt(PitchTypeLine::count).sum();
        // usage 칸에 투구 비율을 넣는다 (타자 화면의 "타율" 자리)
        return raw.stream().map(p -> new PitchTypeLine(p.code(), p.name(), p.count(), p.speed(), p.maxSpeed(),
                pct1(p.count(), total), p.whiff(), p.third(), p.count() * 1000 / Math.max(1, total))).toList();
    }

    private List<Slash> pitcherSplits(long id, int season) {
        return jdbc.query("SELECT side, " + SLASH + " " + """
                 FROM (SELECT pa.event_code,
                         (SELECT p.stand FROM pitches p WHERE p.game_id = pa.game_id AND p.pa_no = pa.pa_no LIMIT 1) side
                       FROM plate_appearances pa JOIN games g ON g.id = pa.game_id
                       WHERE pa.pitcher_id = ? AND g.season = ?) x
                 JOIN event_types e ON e.code = x.event_code WHERE side IN ('L', 'R') GROUP BY side ORDER BY side""",
                (rs, i) -> Slash.of("L".equals(rs.getString(1)) ? "좌타자 상대" : "우타자 상대", rs), id, season);
    }

    /** 던진 공의 위치 분포 (전체 투구 중 비율). */
    private ZoneGrid pitcherZones(long id, int season) {
        List<int[]> cells = jdbc.query("SELECT " + ZONE_COLS + """
                , COUNT(*) n, 0
                FROM pitches p JOIN games g ON g.id = p.game_id
                WHERE p.pitcher_id = ? AND g.season = ? AND p.plate_x IS NOT NULL AND p.sz_top > p.sz_bot
                GROUP BY zc, zr""",
                (rs, i) -> new int[]{rs.getInt(1), rs.getInt(2), rs.getInt(3), rs.getInt(4)}, id, season);
        return ZoneGrid.shares(cells);
    }

    private List<GameLine> pitcherGames(long id, int season) {
        return jdbc.query("""
                SELECT g.id, g.game_date, IF(MAX(pa.is_bottom), g.home_team_id, g.away_team_id) opp, NOT MAX(pa.is_bottom) home,
                       SUM(pa.outs_after - pa.outs_before), SUM(e.is_hit), SUM(pa.runs_scored), SUM(e.code = 'strikeout'),
                       SUM(e.code IN ('walk', 'hit_by_pitch')), COUNT(*)
                FROM plate_appearances pa JOIN games g ON g.id = pa.game_id LEFT JOIN event_types e ON e.code = pa.event_code
                WHERE pa.pitcher_id = ? AND g.season = ?
                GROUP BY g.id, g.game_date, g.away_team_id, g.home_team_id ORDER BY g.game_date DESC, g.id DESC LIMIT 10""",
                (rs, i) -> new GameLine(rs.getLong(1), date(rs.getObject(2, LocalDate.class)), rs.getLong(3),
                        rs.getBoolean(4), innings(rs.getInt(5)) + "이닝 · 피안타 " + rs.getInt(6) + " · 실점 " + rs.getInt(7)
                        + " · 삼진 " + rs.getInt(8) + (rs.getInt(9) > 0 ? " · 볼넷 " + rs.getInt(9) : ""),
                        rs.getInt(10) + "타자"), id, season);
    }

    /**
     * 제구 지표 (season_pitcher_zone, V11): 같은 상황에서 보통 투수가 넣을 존 비율(모델 기대값) 대비 실제.
     * 그 시즌을 학습에 쓰지 않은 모델 값이라 2023(첫 시즌)과 300구 미만 시즌은 없다.
     */
    private Control control(long id, int season) {
        List<ControlSeason> seasons = jdbc.query("""
                SELECT z.season, z.pitches, z.actual, z.expected,
                       (SELECT COUNT(*) FROM season_pitcher_zone o
                        WHERE o.season = z.season AND o.actual - o.expected > z.actual - z.expected) + 1 rnk,
                       (SELECT COUNT(*) FROM season_pitcher_zone o WHERE o.season = z.season) cnt
                FROM season_pitcher_zone z WHERE z.pitcher_id = ? ORDER BY z.season""",
                (rs, i) -> ControlSeason.of(rs.getInt(1), rs.getInt(2), rs.getDouble(3), rs.getDouble(4), rs.getInt(5),
                        rs.getInt(6)), id);
        ControlSeason now = seasons.stream().filter(c -> c.season() == season).findFirst().orElse(null);
        return new Control(now, seasons);
    }

    // ---------- 코스 격자 ----------

    /**
     * 5×5 칸. 가운데 3×3이 스트라이크 존이고 바깥 한 줄씩이 존 밖이다. 가로는 포수 시점 plate_x,
     * 세로는 타자 키에 맞춘 존(sz_bot~sz_top)을 0~1로 바꾼 높이. zc 0=왼쪽 바깥 … 4=오른쪽 바깥, zr 0=높은 바깥 … 4=낮은 바깥.
     */
    static final String ZONE_COLS = """
            CASE WHEN p.plate_x < -0.83 THEN 0 WHEN p.plate_x < -0.2767 THEN 1 WHEN p.plate_x <= 0.2767 THEN 2
                 WHEN p.plate_x <= 0.83 THEN 3 ELSE 4 END zc,
            CASE WHEN (p.plate_z - p.sz_bot) / (p.sz_top - p.sz_bot) > 1 THEN 0
                 WHEN (p.plate_z - p.sz_bot) / (p.sz_top - p.sz_bot) > 0.6667 THEN 1
                 WHEN (p.plate_z - p.sz_bot) / (p.sz_top - p.sz_bot) >= 0.3333 THEN 2
                 WHEN (p.plate_z - p.sz_bot) / (p.sz_top - p.sz_bot) >= 0 THEN 3 ELSE 4 END zr""";

    public record ZoneCell(String text, String sample, int level, boolean inZone, boolean thin) {
    }

    /** level 0~4: 색 진하기. 칸 글자에 값과 표본이 같이 있어 색만으로 읽지 않는다. */
    public record ZoneGrid(String metric, List<List<ZoneCell>> rows, int total) {
        static ZoneGrid shares(List<int[]> cells) {
            int total = cells.stream().mapToInt(c -> c[2]).sum();
            int max = cells.stream().mapToInt(c -> c[2]).max().orElse(1);
            return build("투구 비율", cells, total, c -> {
                double share = total == 0 ? 0 : (double) c[2] / total;
                return new ZoneCell(String.format(Locale.ROOT, "%.1f%%", share * 100), c[2] + "구",
                        level((double) c[2] / Math.max(1, max)), false, false);
            });
        }

        static ZoneGrid rates(List<int[]> cells, String metric) {
            int total = cells.stream().mapToInt(c -> c[2]).sum();
            return build(metric, cells, total, c -> {
                if (c[2] == 0) {
                    return new ZoneCell("-", "0타수", 0, false, true);
                }
                double avg = (double) c[3] / c[2];
                // 타율 .150 이하 → 0, .400 이상 → 4
                int lv = (int) Math.max(0, Math.min(4, Math.round((avg - 0.150) / 0.0625)));
                boolean thin = c[2] < MIN_SAMPLE;   // 1타수 1안타 같은 칸이 가장 진하게 보이지 않게 색을 뺀다
                return new ZoneCell(rate3(avg), c[2] + "타수", thin ? 0 : lv, false, thin);
            });
        }

        private static ZoneGrid build(String metric, List<int[]> cells, int total,
                                      java.util.function.Function<int[], ZoneCell> f) {
            List<List<ZoneCell>> rows = new ArrayList<>();
            for (int r = 0; r < 5; r++) {
                List<ZoneCell> row = new ArrayList<>();
                for (int c = 0; c < 5; c++) {
                    int cc = c, rr = r;
                    int[] cell = cells.stream().filter(x -> x[0] == cc && x[1] == rr).findFirst()
                            .orElse(new int[]{c, r, 0, 0});
                    ZoneCell z = f.apply(cell);
                    boolean in = r >= 1 && r <= 3 && c >= 1 && c <= 3;
                    row.add(new ZoneCell(z.text(), z.sample(), z.level(), in, z.thin()));
                }
                rows.add(row);
            }
            return new ZoneGrid(metric, rows, total);
        }

        private static int level(double ratio) {
            return (int) Math.min(4, Math.floor(ratio * 5));
        }
    }

    // ---------- 표시용 ----------

    static String koPitch(String code, String fallback) {
        return switch (code) {
            case "FF" -> "직구";
            case "SI" -> "투심·싱커";
            case "FC" -> "커터";
            case "SL" -> "슬라이더";
            case "ST" -> "스위퍼";
            case "SV" -> "슬러브";
            case "CU" -> "커브";
            case "CH" -> "체인지업";
            case "FO" -> "포크";
            case "KN" -> "너클볼";
            default -> fallback;
        };
    }

    static String rate3(double v) {
        String s = String.format(Locale.ROOT, "%.3f", v);
        return s.startsWith("0") ? s.substring(1) : s;
    }

    static String pct1(int num, int den) {
        return den == 0 ? "-" : String.format(Locale.ROOT, "%.1f%%", 100.0 * num / den);
    }

    /** 아웃 수를 이닝으로: 7 → "2⅓". */
    static String innings(int outs) {
        int whole = outs / 3, rest = outs % 3;
        return (whole == 0 && rest > 0 ? "" : String.valueOf(whole)) + (rest == 1 ? "⅓" : rest == 2 ? "⅔" : "");
    }

    static String signed2(double v) {
        double r = Math.round(v * 100) / 100.0;
        return (r > 0 ? "+" : r < 0 ? "−" : "") + String.format(Locale.ROOT, "%.2f", Math.abs(r));
    }

    static String pointText(double v) {
        long p = Math.round(v * 100);
        return (p > 0 ? "+" : p < 0 ? "−" : "") + Math.abs(p) + "%p";
    }

    private static String date(LocalDate d) {
        return d.getMonthValue() + "월 " + d.getDayOfMonth() + "일";
    }

    private static String moment(LocalDate date, Integer inning, boolean bottom, String event) {
        if (date == null || inning == null) {
            return null;
        }
        return date(date) + " " + inning + "회" + (bottom ? "말 " : "초 ") + (event == null ? "주루 플레이" : event);
    }

    // ---------- 자료형 ----------

    public record SearchResult(long id, String name, String teamName, int season, String role) {
    }

    public record Slash(String label, int pa, String avg, String obp, String slg, String ops, int hr, String kRate) {
        static Slash of(String label, java.sql.ResultSet rs) throws java.sql.SQLException {
            int ab = rs.getInt("ab"), h = rs.getInt("h"), tb = rs.getInt("tb"), bb = rs.getInt("bb"),
                    hbp = rs.getInt("hbp"), sf = rs.getInt("sf"), pa = rs.getInt("pa");
            return of(label, pa, ab, h, tb, bb, hbp, sf, rs.getInt("hr"), rs.getInt("so"));
        }

        static Slash of(String label, int pa, int ab, int h, int tb, int bb, int hbp, int sf, int hr, int so) {
            double avg = ab == 0 ? 0 : (double) h / ab;
            int obpDen = ab + bb + hbp + sf;
            double obp = obpDen == 0 ? 0 : (double) (h + bb + hbp) / obpDen;
            double slg = ab == 0 ? 0 : (double) tb / ab;
            return new Slash(label, pa, ab == 0 ? "-" : rate3(avg), obpDen == 0 ? "-" : rate3(obp),
                    ab == 0 ? "-" : rate3(slg), obpDen == 0 ? "-" : rate3(obp + slg), hr, pct1(so, pa));
        }
    }

    public record BattingSeason(int season, int games, int pa, int ab, int h, int hr, int bb, int so, Slash slash,
                                int doubles, int triples) {
        static BattingSeason of(int season, int games, int pa, int ab, int h, int d2, int d3, int hr, int bb, int hbp,
                                int so, int sf) {
            int tb = h + d2 + 2 * d3 + 3 * hr;
            return new BattingSeason(season, games, pa, ab, h, hr, bb, so,
                    Slash.of(String.valueOf(season), pa, ab, h, tb, bb, hbp, sf, hr, so), d2, d3);
        }
    }

    /** runs는 자책 여부를 구분하지 않은 실점이라 평균자책점 대신 "9이닝당 실점"으로 보여 준다. */
    public record PitchingSeason(int season, int games, int bf, String innings, String ra9, String whip, String kRate,
                                 String bbRate, int so, int bb, int hr, int pitches, String oppAvg) {
        static PitchingSeason of(int season, int games, int bf, int outs, int h, int hr, int bb, int hbp, int so,
                                 int runs, int pitches) {
            double ip = outs / 3.0;
            int ab = Math.max(0, bf - bb - hbp);   // 희생타는 빠지지 않은 근사
            return new PitchingSeason(season, games, bf, PlayerProfileService.innings(outs),
                    outs == 0 ? "-" : String.format(Locale.ROOT, "%.2f", runs * 27.0 / outs),
                    outs == 0 ? "-" : String.format(Locale.ROOT, "%.2f", (h + bb) / ip),
                    pct1(so, bf), pct1(bb, bf), so, bb, hr, pitches, ab == 0 ? "-" : rate3((double) h / ab));
        }
    }

    /** 타자 화면: usage=스윙률, whiff=헛스윙률, third=그 구종으로 끝난 타석 타율. 투수 화면: usage=투구 비율, third=존 안 비율. */
    public record PitchTypeLine(String code, String name, int count, String speed, String maxSpeed, String usage,
                                String whiff, String third, int sample) {
    }

    public record GameLine(long gameId, String date, long opponentId, boolean home, String line, String extra) {
    }

    public record Wpa(String role, String value, int pa, Long teamId, String teamName, Long bestGameId,
                      String bestMoment, String bestPoint) {
    }

    public record BatterDetail(BattingSeason season, List<BattingSeason> career, List<Slash> situations,
                               List<PitchTypeLine> pitchTypes, ZoneGrid zones, List<GameLine> games) {
    }

    public record PitcherDetail(PitchingSeason season, List<PitchingSeason> career, List<PitchTypeLine> arsenal,
                                List<Slash> splits, ZoneGrid zones, List<GameLine> games, Control control) {
    }

    public record Control(ControlSeason current, List<ControlSeason> seasons) {
    }

    /** diff = 실제 - 기대 (%p), tone은 화면 색 (above/below/even). */
    public record ControlSeason(int season, int pitches, String actual, String expected, String diff, String tone,
                                int rank, int of) {
        static ControlSeason of(int season, int pitches, double actual, double expected, int rank, int of) {
            double d = (actual - expected) * 100;
            double r = Math.round(d * 10) / 10.0;
            String diff = (r > 0 ? "+" : r < 0 ? "−" : "") + String.format(Locale.ROOT, "%.1f%%p", Math.abs(r));
            return new ControlSeason(season, pitches, String.format(Locale.ROOT, "%.1f%%", actual * 100),
                    String.format(Locale.ROOT, "%.1f%%", expected * 100), diff,
                    r >= 1 ? "above" : r <= -1 ? "below" : "even", rank, of);
        }
    }

    public record Profile(long id, String name, Long teamId, String teamName, List<Integer> seasons, int season,
                          boolean pitcherFirst, BatterDetail batter, PitcherDetail pitcher, List<Wpa> wpa,
                          Map<Long, String> teamNames) {
    }
}
