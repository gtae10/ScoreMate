package kbodatalab.domain.prediction;

import lombok.RequiredArgsConstructor;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.stereotype.Service;
import org.springframework.transaction.annotation.Transactional;

import java.time.LocalDate;
import java.util.List;
import java.util.Locale;

/**
 * 선수별 승리 기여도(WPA) 시즌 순위. pipeline/predictions.py가 만든 season_wpa(V10)를 읽는다.
 * WPA 1.0은 "혼자서 1승만큼 승률을 끌어올렸다"는 뜻이다.
 */
@Service
@RequiredArgsConstructor
@Transactional(readOnly = true)
public class WpaService {

    private final JdbcTemplate jdbc;

    public List<Integer> seasons() {
        return jdbc.queryForList("SELECT DISTINCT season FROM season_wpa ORDER BY season DESC", Integer.class);
    }

    /** role: BATTER 또는 PITCHER. WPA가 큰 순서. */
    public List<Leader> leaders(int season, String role, int limit) {
        return leaders(season, role, limit, null);
    }

    /** teamId가 있으면 그 팀(그 시즌 타석이 가장 많은 팀) 선수만. */
    public List<Leader> leaders(int season, String role, int limit, Long teamId) {
        return jdbc.query("""
                SELECT p.name, t.name, w.pa, w.wpa, w.wpa_plus, w.wpa_minus,
                       w.best_game_id, w.best_wpa, g.game_date, pa.inning, pa.is_bottom, e.name_ko, w.person_id
                FROM season_wpa w
                JOIN people p ON p.id = w.person_id
                LEFT JOIN teams t ON t.id = w.team_id
                LEFT JOIN games g ON g.id = w.best_game_id
                LEFT JOIN plate_appearances pa ON pa.game_id = w.best_game_id AND pa.pa_no = w.best_pa_no
                LEFT JOIN event_types e ON e.code = pa.event_code
                WHERE w.season = ? AND w.role = ? AND (? IS NULL OR w.team_id = ?)
                ORDER BY w.wpa DESC, w.person_id
                LIMIT ?""",
                (rs, i) -> new Leader(i + 1, rs.getString(1), rs.getString(2), rs.getInt(3),
                        signed(rs.getDouble(4)), signed(rs.getDouble(5)), signed(rs.getDouble(6)),
                        (Long) rs.getObject(7, Long.class),
                        momentText(rs.getObject(9, LocalDate.class), (Integer) rs.getObject(10, Integer.class),
                                rs.getBoolean(11), rs.getString(12), "BATTER".equals(role)),
                        pointText(rs.getDouble(8)), rs.getLong(13)),
                season, role, teamId, teamId, limit);
    }

    /** +3.21 / -0.40 (소수 둘째 자리, 부호 항상 표시) */
    static String signed(double v) {
        double r = Math.round(v * 100) / 100.0;
        return (r > 0 ? "+" : r < 0 ? "−" : "") + String.format(Locale.ROOT, "%.2f", Math.abs(r));
    }

    /** 한 타석의 승률 변화를 %p로: +42%p */
    static String pointText(double v) {
        long p = Math.round(v * 100);
        return (p > 0 ? "+" : p < 0 ? "−" : "") + Math.abs(p) + "%p";
    }

    /** 8월 4일 9회말 홈런. 투수는 결과 앞에 "상대 타자"를 붙이지 않고 그대로 쓴다. */
    static String momentText(LocalDate date, Integer inning, boolean bottom, String event, boolean batter) {
        if (date == null || inning == null) {
            return null;
        }
        String what = event == null ? (batter ? "주루 플레이" : "주루 플레이 저지") : event;
        return date.getMonthValue() + "월 " + date.getDayOfMonth() + "일 " + inning + "회" + (bottom ? "말 " : "초 ") + what;
    }

    public record Leader(int rank, String name, String teamName, int pa, String wpa, String plus, String minus,
                         Long bestGameId, String bestMoment, String bestPoint, long personId) {
    }
}
