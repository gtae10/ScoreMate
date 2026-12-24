package kbodatalab.domain.team;

import kbodatalab.domain.team.TeamStatsService.Game;
import org.junit.jupiter.api.Test;

import java.time.LocalDate;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

/** 경기 결과로 순위와 팀 상세를 계산 (DB 없이). */
class TeamStatsServiceTest {

    private static final Map<Long, String> TEAMS = Map.of(1L, "LG", 2L, "KT", 3L, "SSG");
    private static final LocalDate D = LocalDate.of(2026, 4, 1);

    // LG: KT에 2승(홈 5:3, 원정 2:1), SSG에 1패(1:4) 1무(2:2) / KT: SSG에 1승(3:0)
    private static final List<Game> GAMES = List.of(
            new Game(1, D, 1, 2, 5, 3),
            new Game(2, D.plusDays(1), 2, 1, 1, 2),
            new Game(3, D.plusDays(2), 3, 1, 4, 1),
            new Game(4, D.plusDays(3), 1, 3, 2, 2),
            new Game(5, D.plusMonths(1), 2, 3, 3, 0));

    @Test
    void 순위는_무승부를_뺀_승률_순이고_게임차와_연속_기록을_낸다() {
        var rows = TeamStatsService.standings(GAMES, TEAMS);

        assertThat(rows).extracting(TeamStatsService.StandingRow::teamName).containsExactly("LG", "SSG", "KT");
        var lg = rows.get(0);
        assertThat(lg.wins()).isEqualTo(2);
        assertThat(lg.losses()).isEqualTo(1);
        assertThat(lg.draws()).isEqualTo(1);
        assertThat(lg.pct()).isEqualTo(".667");
        assertThat(lg.gamesBehind()).isEqualTo("-");
        assertThat(lg.streak()).isEqualTo("1무");
        assertThat(lg.last10()).isEqualTo("2승 1무 1패");
        assertThat(lg.runDiff()).isEqualTo("0");    // 득점 10, 실점 10
        var kt = rows.get(2);
        assertThat(kt.pct()).isEqualTo(".333");
        assertThat(kt.gamesBehind()).isEqualTo("1.0");   // ((2-1) + (2-1)) / 2
        assertThat(rows.get(1).rank()).isEqualTo(2);     // SSG 1승 1패 1무 .500
    }

    @Test
    void 팀_상세는_상대_전적_상황별_월별_추이를_낸다() {
        var d = TeamStatsService.detail(1, GAMES, TEAMS, List.of());

        assertThat(d.record().rank()).isEqualTo(1);
        assertThat(d.headToHead()).extracting(TeamStatsService.HeadToHead::teamName).containsExactly("SSG", "KT");
        assertThat(d.headToHead().get(1).wins()).isEqualTo(2);
        assertThat(d.headToHead().get(1).tone()).isEqualTo("win");
        assertThat(d.splits().get(0)).extracting("label", "wins", "draws").containsExactly("홈", 1, 1);
        assertThat(d.splits().get(2)).extracting("label", "wins").containsExactly("1점 차", 1);
        assertThat(d.months()).extracting(TeamStatsService.Split::label).containsExactly("4월");
        assertThat(d.trend().peak()).isEqualTo("+2");
        assertThat(d.trend().peakGame()).isEqualTo(2);
        assertThat(d.trend().last()).isEqualTo("+1");
        assertThat(d.trend().raw()).startsWith("M");
        assertThat(d.trend().smooth()).startsWith("M").contains(" C");
        assertThat(d.trend().points()).hasSize(4);
        assertThat(d.trend().points().get(2))   // 3번째 경기: SSG 원정 1:4 패, 마진 +2 → +1
                .extracting("game", "opponent", "score", "result", "margin")
                .containsExactly(3, "@ SSG", "1 : 4", "패", "+1");
        assertThat(d.trend().topLabel()).isEqualTo("+2");
        assertThat(d.trend().bottomLabel()).isEqualTo("−1");
        assertThat(d.recent()).extracting(TeamStatsService.Recent::result).containsExactly("무", "패", "승", "승");
        assertThat(d.recent().get(0).opponent()).isEqualTo("vs SSG");
    }

    @Test
    void 팀_지표_순위는_수비_지표를_낮을수록_좋게_센다() {
        var lines = List.of(
                new TeamStatsService.TeamLine(1, true, 100, 30, 40, 3, 10, 0, 0, 20, 110),
                new TeamStatsService.TeamLine(2, true, 100, 25, 35, 1, 5, 0, 0, 25, 105),
                new TeamStatsService.TeamLine(1, false, 100, 20, 30, 2, 5, 0, 0, 30, 105),
                new TeamStatsService.TeamLine(2, false, 100, 28, 30, 2, 12, 0, 0, 15, 112));
        var m = TeamStatsService.ranked(lines, 1);

        assertThat(m).extracting(TeamStatsService.Metric::label).contains("타율", "피안타율");
        assertThat(m.get(0)).extracting("value", "rank", "of").containsExactly(".300", 1, 2);
        var oppAvg = m.stream().filter(x -> x.label().equals("피안타율")).findFirst().orElseThrow();
        assertThat(oppAvg.rank()).isEqualTo(1);   // .200 < .280
        assertThat(TeamStatsService.luckText(0.2)).contains("거의 같습니다");
        assertThat(TeamStatsService.luckText(-2.6)).startsWith("득실로 본 기대보다 3승 덜");
    }
}
