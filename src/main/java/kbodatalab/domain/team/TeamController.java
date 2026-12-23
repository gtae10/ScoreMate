package kbodatalab.domain.team;

import kbodatalab.common.ApiResponse;
import kbodatalab.domain.match.League;
import kbodatalab.dto.response.TeamResponse;
import lombok.RequiredArgsConstructor;
import org.springframework.web.bind.annotation.*;

import java.util.List;

@RestController
@RequestMapping("/api/teams")
@RequiredArgsConstructor
public class TeamController {

    private final TeamService teamService;

    @GetMapping
    public ApiResponse<List<TeamResponse>> getTeams(@RequestParam League league) {
        return ApiResponse.success(teamService.getTeamsByLeague(league));
    }

    @GetMapping("/{teamId}")
    public ApiResponse<TeamResponse> getTeam(@PathVariable Long teamId) {
        return ApiResponse.success(teamService.getTeam(teamId));
    }
}
