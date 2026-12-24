package kbodatalab.web;

import kbodatalab.domain.player.PlayerProfileService;
import kbodatalab.domain.prediction.WpaService;
import lombok.RequiredArgsConstructor;
import org.springframework.http.HttpStatus;
import org.springframework.stereotype.Controller;
import org.springframework.ui.Model;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestParam;
import org.springframework.web.server.ResponseStatusException;

import java.util.List;

@Controller
@RequiredArgsConstructor
public class PlayerPageController {

    static final int WPA_LIMIT = 15;

    private final PlayerProfileService profileService;
    private final WpaService wpaService;

    @GetMapping("/players")
    public String players(@RequestParam(required = false) String q,
                          @RequestParam(required = false) Integer season,
                          @RequestParam(required = false, defaultValue = "batter") String role, Model model) {
        boolean searched = q != null && !q.isBlank();
        model.addAttribute("query", q);
        model.addAttribute("results", searched ? profileService.search(q) : List.of());
        model.addAttribute("searched", searched);

        // 선수별 승리 기여도(WPA) 시즌 순위. 시즌이 없거나 잘못되면 가장 최근 시즌.
        List<Integer> seasons = wpaService.seasons();
        int wpaSeason = (season != null && seasons.contains(season)) ? season : seasons.isEmpty() ? 0 : seasons.get(0);
        boolean pitcher = "pitcher".equals(role);
        model.addAttribute("wpaSeasons", seasons);
        model.addAttribute("wpaSeason", wpaSeason);
        model.addAttribute("wpaRole", pitcher ? "pitcher" : "batter");
        model.addAttribute("wpaLeaders", seasons.isEmpty() ? List.of()
                : wpaService.leaders(wpaSeason, pitcher ? "PITCHER" : "BATTER", WPA_LIMIT).stream()
                        .map(l -> new WpaRow(l, TeamBadgeMapper.badgeFor(l.teamName()))).toList());

        return "players";
    }

    @GetMapping("/players/{id}")
    public String playerDetail(@PathVariable long id, @RequestParam(required = false) Integer season,
                               @RequestParam(required = false) String view, Model model) {
        PlayerProfileService.Profile profile = profileService.profile(id, season)
                .orElseThrow(() -> new ResponseStatusException(HttpStatus.NOT_FOUND, "선수 기록이 없습니다"));
        // 타자·투수 기록이 둘 다 있으면 view로 고른다 (기본은 더 많이 나온 쪽)
        boolean showPitcher = profile.pitcher() != null
                && ("pitcher".equals(view) || (!"batter".equals(view) && profile.pitcherFirst()) || profile.batter() == null);
        model.addAttribute("p", profile);
        model.addAttribute("showPitcher", showPitcher);
        model.addAttribute("badge", TeamBadgeMapper.badgeFor(profile.teamName()));
        return "player-detail";
    }

    public record WpaRow(WpaService.Leader leader, TeamBadgeMapper.TeamBadge badge) {
    }
}
