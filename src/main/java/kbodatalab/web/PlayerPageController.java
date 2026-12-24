package kbodatalab.web;

import kbodatalab.domain.player.PlayerService;
import kbodatalab.domain.prediction.WpaService;
import kbodatalab.dto.response.PlayerRecordResponse;
import kbodatalab.dto.response.PlayerResponse;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Controller;
import org.springframework.ui.Model;
import org.springframework.web.bind.annotation.GetMapping;
import org.springframework.web.bind.annotation.PathVariable;
import org.springframework.web.bind.annotation.RequestParam;

import java.util.List;

@Controller
@RequiredArgsConstructor
public class PlayerPageController {

    static final int WPA_LIMIT = 15;

    private final PlayerService playerService;
    private final WpaService wpaService;

    @GetMapping("/players")
    public String players(@RequestParam(required = false) String q,
                          @RequestParam(required = false) Integer season,
                          @RequestParam(required = false, defaultValue = "batter") String role, Model model) {
        List<PlayerResponse> results = (q != null && !q.isBlank())
                ? playerService.search(q)
                : List.of();

        model.addAttribute("query", q);
        model.addAttribute("results", results);
        model.addAttribute("searched", q != null && !q.isBlank());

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
    public String playerDetail(@PathVariable Long id, Model model) {
        PlayerResponse player = playerService.getPlayer(id);
        List<PlayerRecordResponse> records = playerService.getPlayerRecords(id);

        TeamBadgeMapper.TeamBadge badge = TeamBadgeMapper.badgeFor(player.teamName());

        model.addAttribute("player", player);
        model.addAttribute("badgeCode", badge.code());
        model.addAttribute("badgeColor", badge.color());
        model.addAttribute("records", records);
        model.addAttribute("isPitcher", "PITCHER".equals(player.position()));

        return "player-detail";
    }

    public record WpaRow(WpaService.Leader leader, TeamBadgeMapper.TeamBadge badge) {
    }
}
