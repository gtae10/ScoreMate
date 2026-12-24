package kbodatalab.web;

import kbodatalab.domain.pipeline.PipelineRunService;
import lombok.RequiredArgsConstructor;
import org.springframework.stereotype.Controller;
import org.springframework.ui.Model;
import org.springframework.web.bind.annotation.GetMapping;

/** 파이프라인 실행 이력 (적재 → 변환 → 집계 → 학습 → 예측 → 검증). */
@Controller
@RequiredArgsConstructor
public class PipelinePageController {

    static final int LIMIT = 20;

    private final PipelineRunService pipelineRunService;

    @GetMapping("/pipeline")
    public String pipeline(Model model) {
        model.addAttribute("history", pipelineRunService.recent(LIMIT));
        model.addAttribute("limit", LIMIT);
        return "pipeline";
    }
}
