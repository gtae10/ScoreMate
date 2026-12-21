package ScoreMate.ScoreMate.domain.match;

import ScoreMate.ScoreMate.domain.team.Team;
import org.springframework.data.jpa.repository.JpaRepository;
import org.springframework.data.jpa.repository.Query;

import java.time.LocalDate;
import java.util.List;
import java.util.Optional;

public interface MatchRepository extends JpaRepository<Match, Long> {

    Optional<Match> findByExternalId(String externalId);

    boolean existsByExternalId(String externalId);

    /** 경기의 자연키 (league, game_date, home_team_id, doubleheader_no) — 유일 인덱스로 찾는다. */
    Optional<Match> findByLeagueAndGameDateAndHomeAndDoubleheaderNo(League league, LocalDate gameDate, Team home,
                                                                     int doubleheaderNo);

    List<Match> findByStatus(Match.MatchStatus status);

    /**
     * 날짜별 경기 목록. 자연키 유일 인덱스의 앞부분(league, game_date)으로 찾고,
     * 화면에 쓰는 두 팀을 같은 쿼리로 가져와 경기마다 팀을 따로 조회하지 않는다(N+1 방지).
     */
    @Query("""
            select m from Match m join fetch m.home join fetch m.away
            where m.league = :league and m.gameDate = :date
            order by m.startTime, m.doubleheaderNo, m.id
            """)
    List<Match> findByLeagueAndDate(League league, LocalDate date);
}
