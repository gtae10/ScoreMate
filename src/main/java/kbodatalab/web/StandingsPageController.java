package kbodatalab.web;

import kbodatalab.domain.prediction.WpaService;
import kbodatalab.domain.team.TeamStatsService;
import lombok.RequiredArgsConstructor;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Controller;
import org.springframework.ui.Model;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.server.ResponseStatusException;

import java.util.List;

/** 순위표와 팀 상세. 둘 다 경기 결과에서 계산한다 (TeamStatsService). */
@Controller
@RequiredArgsConstructor
public class StandingsPageController {

    private final TeamStatsService teamStatsService;
    private final WpaService wpaService;

    @GetMapping("/standings")
    public String standings(@RequestParam(required = false) Integer season, Model model) {
        List<Integer> seasons = teamStatsService.seasons();
        int target = pick(season, seasons);
        model.addAttribute("seasons", seasons);
        model.addAttribute("season", target);
        model.addAttribute("standings", seasons.isEmpty() ? List.of()
                : teamStatsService.standings(target).stream().map(StandingsPageController::withBadge).toList());
        return "standings";
    }

    @GetMapping("/teams/{id}")
    public String team(@PathVariable long id, @RequestParam(required = false) Integer season, Model model) {
        List<Integer> seasons = teamStatsService.seasons();
        int target = pick(season, seasons);
        TeamStatsService.TeamDetail detail = teamStatsService.detail(id, target)
                .orElseThrow(() -> new ResponseStatusException(HttpStatus.NOT_FOUND, "팀 기록이 없습니다"));
        TeamBadgeMapper.TeamBadge badge = TeamBadgeMapper.badgeFor(detail.teamName());
        model.addAttribute("seasons", seasons);
        model.addAttribute("season", target);
        model.addAttribute("team", detail);
        model.addAttribute("badge", badge);
        model.addAttribute("opponentBadges", detail.headToHead().stream()
                .map(h -> TeamBadgeMapper.badgeFor(h.teamName())).toList());
        model.addAttribute("topBatters", wpaService.leaders(target, "BATTER", 3, id));
        model.addAttribute("topPitchers", wpaService.leaders(target, "PITCHER", 3, id));
        return "team";
    }

    private static int pick(Integer season, List<Integer> seasons) {
        if (season != null && seasons.contains(season)) {
            return season;
        }
        return seasons.isEmpty() ? 0 : seasons.get(0);
    }

    private static StandingView withBadge(TeamStatsService.StandingRow r) {
        return new StandingView(r, TeamBadgeMapper.badgeFor(r.teamName()));
    }

    public record StandingView(TeamStatsService.StandingRow row, TeamBadgeMapper.TeamBadge badge) {
    }
}
