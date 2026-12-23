package kbodatalab.domain.team;

import kbodatalab.common.ApiResponse;
import kbodatalab.domain.match.League;
import kbodatalab.dto.response.StandingResponse;
import lombok.RequiredArgsConstructor;
import org.springframework.web.bind.annotation.*;

import java.time.Year;
import java.util.List;

@RestController
@RequestMapping("/api/standings")
@RequiredArgsConstructor
public class StandingController {

    private final StandingService standingService;

    @GetMapping
    public ApiResponse<List<StandingResponse>> getStandings(
            @RequestParam League league,
            @RequestParam(required = false) Integer season
    ) {
        int targetSeason = season != null ? season : Year.now().getValue();
        return ApiResponse.success(standingService.getStandings(league, targetSeason));
    }
}
