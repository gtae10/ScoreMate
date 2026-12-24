package kbodatalab.test;

import org.flywaydb.core.Flyway;
import org.junit.jupiter.api.AfterAll;
import org.junit.jupiter.api.BeforeAll;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.jdbc.core.JdbcTemplate;
import org.springframework.test.context.DynamicPropertyRegistry;
import org.springframework.test.context.DynamicPropertySource;

import java.nio.file.Files;
import java.nio.file.Path;
import java.sql.DriverManager;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

import static org.assertj.core.api.Assertions.assertThat;

/**
 * 빈 DB에 마이그레이션만으로 스키마를 만들고, 그 스키마가 JPA 엔티티와 맞는지(ddl-auto: validate)
 * 확인한다. 개발 DB를 건드리지 않도록 별도의 kbodatalab_migration_test DB를 root로 만들었다 지운다.
 */
@SpringBootTest
class MigrationReproducibilityTest {

    private static final String DB = "kbodatalab_migration_test";
    private static final Map<String, String> ENV = readEnv();
    private static final String SERVER_URL = ENV.get("DB_URL").replaceFirst("/[^/?]+(\\?|$)", "/$1");

    /** 프로젝트 루트 .env를 읽고, 같은 이름의 환경변수가 있으면 그 값을 쓴다. */
    private static Map<String, String> readEnv() {
        Map<String, String> env = new HashMap<>();
        try {
            for (String line : Files.readAllLines(Path.of(".env"))) {
                int eq = line.indexOf('=');
                if (eq > 0 && !line.isBlank() && !line.stripLeading().startsWith("#")) {
                    env.put(line.substring(0, eq).trim(), line.substring(eq + 1).trim());
                }
            }
        } catch (java.io.IOException ignored) {
            // .env가 없으면 환경변수만 쓴다
        }
        env.putAll(System.getenv());
        return env;
    }

    @Autowired
    private Flyway flyway;

    @Autowired
    private JdbcTemplate jdbc;

    @BeforeAll
    static void createDatabase() throws Exception {
        execute("DROP DATABASE IF EXISTS " + DB, "CREATE DATABASE " + DB);
    }

    @AfterAll
    static void dropDatabase() throws Exception {
        execute("DROP DATABASE IF EXISTS " + DB);
    }

    private static void execute(String... sqls) throws Exception {
        try (var conn = DriverManager.getConnection(SERVER_URL, "root", ENV.get("DB_ROOT_PASSWORD"));
             var stmt = conn.createStatement()) {
            for (String sql : sqls) {
                stmt.execute(sql);
            }
        }
    }

    @DynamicPropertySource
    static void useTestDatabase(DynamicPropertyRegistry registry) {
        registry.add("spring.datasource.url", () -> SERVER_URL.replaceFirst("/(\\?|$)", "/" + DB + "$1"));
        registry.add("spring.datasource.username", () -> "root");
        registry.add("spring.datasource.password", () -> ENV.get("DB_ROOT_PASSWORD"));
    }

    @Test
    void 빈_DB에서_모든_마이그레이션이_적용되고_엔티티와_맞는다() {
        // 컨텍스트가 떴다는 것 자체가 Hibernate validate 통과를 뜻한다.
        assertThat(flyway.info().applied()).extracting(m -> m.getVersion().getVersion())
                .containsExactly("1", "2", "3", "4", "5", "6", "7", "8", "9", "10", "11");
        assertThat(flyway.info().pending()).isEmpty();

        List<String> tables = jdbc.queryForList(
                "SELECT table_name FROM information_schema.tables WHERE table_schema = ?", String.class, DB);
        assertThat(tables).contains("raw_pitches", "games", "game_live_states", "plate_appearances", "pitches", "people",
                        "season_batting", "season_pitching", "run_expectancy", "season_pitch_types",
                        "model_versions", "game_predictions", "pa_win_probs", "game_starters",
                        "pipeline_runs", "pipeline_step_runs", "season_wpa", "season_pitcher_zone")
                .doesNotContain("matches", "users", "meetups", "meetup_participants", "predictions");
        assertThat(jdbc.queryForObject("SELECT COUNT(*) FROM teams WHERE code IS NOT NULL", Integer.class))
                .isEqualTo(10);

        // V4: 복합 인덱스가 외래 키용 단일 인덱스를 대신한다 (인덱스 수가 늘지 않아야 한다)
        List<String> indexes = jdbc.queryForList(
                "SELECT DISTINCT index_name FROM information_schema.statistics "
                        + "WHERE table_schema = ? AND table_name IN ('pitches', 'plate_appearances')", String.class, DB);
        assertThat(indexes).contains("idx_pa_batter_pitcher", "idx_pitch_pitcher_mix")
                .doesNotContain("fk_pa_batter", "fk_pitch_pitcher");
    }
}
