package kbodatalab;

import kbodatalab.crawler.KboScheduler;
import org.junit.jupiter.api.Test;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.context.ApplicationContext;

import static org.assertj.core.api.Assertions.assertThat;

@SpringBootTest
class KboDataLabApplicationTests {

	@Test
	void contextLoads() {
	}

	@Test
	void 크롤러_스케줄러는_기본으로_꺼져_있다(@Autowired ApplicationContext context) {
		assertThat(context.getBeanNamesForType(KboScheduler.class)).isEmpty();
	}

}
