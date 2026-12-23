"""홈팀 승리 확률 모델 후보들. (저장한 모델을 다른 코드에서 불러올 수 있게 학습 스크립트와 분리)"""
import itertools

import numpy as np
import pandas as pd
from sklearn.compose import ColumnTransformer
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import FunctionTransformer, StandardScaler

FEATURES = ["inning", "is_bottom", "outs", "on1", "on2", "on3", "score_diff"]


def interactions(x):
    """점수 차는 경기가 끝나갈수록 중요해지므로 남은 이닝과의 상호작용을 넣는다."""
    sign = np.where(x.is_bottom == 1, 1, -1)  # 주자는 공격팀에 유리
    # 남은 시간은 반이닝 단위로만 센다. 이번 반이닝의 아웃은 공격팀 기회만 줄이고 상대 팀 차례 수는 그대로라서,
    # 아웃을 넣으면 "아웃이 늘면 앞선 공격팀이 유리해지는" 잘못된 관계가 생겼다 (성질 검사에서 329건 위반).
    left = np.clip(9 - x.inning + np.where(x.is_bottom == 1, 0.5, 1), 0.25, None)
    return np.column_stack([x.score_diff, x.score_diff / np.sqrt(left), sign, sign * x.outs,
                            *(sign * x[b] / np.sqrt(left) for b in ("on1", "on2", "on3"))])


class MarkovWinProb:
    """주자·아웃 상황별 "이닝 끝까지 낼 점수" 분포를 배우고, 남은 이닝을 이어 붙여 승률을 계산한다.

    드문 상황(9회말 만루 등)도 모든 이닝의 같은 주자·아웃 상황에서 배운 분포를 쓰므로 안정적이다.
    두 팀의 실력은 같다고 보고, 홈 이점은 초/말 득점 분포 차이로만 반영한다.
    """
    MAX_DIFF, MAX_RUNS = 30, 15

    def __init__(self, max_inning=11):  # 2025년부터 정규시즌 연장은 11회까지
        self.max_inning = max_inning

    @staticmethod
    def _state(x):
        return (x.outs * 8 + x.on1 + 2 * x.on2 + 4 * x.on3).to_numpy(int)

    def fit(self, df, y=None):
        d = df[df.inning <= 8]  # 9회 이후는 끝내기로 득점이 잘려서 제외
        counts = np.zeros((2, 24, self.MAX_RUNS + 1))
        np.add.at(counts, (d.is_bottom.to_numpy(int), self._state(d), d.runs_rest.clip(upper=self.MAX_RUNS)), 1)
        self.runs_ = counts / counts.sum(2, keepdims=True)
        # win/tie[이닝, 초말, 점수차]: 그 하프이닝이 "끝난 뒤"의 홈 승리/무승부 확률
        diffs = np.arange(-self.MAX_DIFF, self.MAX_DIFF + 1)
        self.win_ = np.zeros((self.max_inning + 1, 2, len(diffs)))
        self.tie_ = np.zeros_like(self.win_)
        for inning in range(self.max_inning, 0, -1):
            for half in (1, 0):
                if half == 0:
                    nxt = (inning, 1)
                else:
                    nxt = (inning + 1, 0)
                if nxt[0] <= self.max_inning:
                    win, tie = self._value(*nxt, np.zeros(len(diffs), int), diffs)
                else:
                    win, tie = (diffs > 0).astype(float), (diffs == 0).astype(float)
                if inning >= 9:  # 9회초 뒤 홈이 앞서거나, 9회말 이후 동점이 아니면 종료
                    over = diffs > 0 if half == 0 else diffs != 0
                    win, tie = np.where(over, diffs > 0, win), np.where(over, 0, tie)
                self.win_[inning, half], self.tie_[inning, half] = win, tie
        return self

    def _value(self, inning, half, state, diff):
        inning, half, diff = (np.broadcast_to(v, np.shape(state)) for v in (inning, half, diff))
        inning = np.minimum(inning, self.max_inning)
        r = np.arange(self.MAX_RUNS + 1)
        after = np.asarray(diff)[:, None] + np.where(half == 1, 1, -1)[:, None] * r
        after = np.clip(after, -self.MAX_DIFF, self.MAX_DIFF) + self.MAX_DIFF
        p = self.runs_[half, state]
        i, h = inning[:, None], half[:, None]
        return (p * self.win_[i, h, after]).sum(1), (p * self.tie_[i, h, after]).sum(1)

    def predict_proba(self, x):
        win, tie = self._value(x.inning.to_numpy(int), x.is_bottom.to_numpy(int), self._state(x),
                               x.score_diff.to_numpy(int))
        p = np.clip(win / np.maximum(1 - tie, 1e-9), 0.001, 0.999)  # 무승부가 아닐 때의 승률
        return np.column_stack([1 - p, p])


def property_checks(model):
    """모든 상황 조합에서 야구 상식 규칙을 어기는 경우를 센다. {규칙: {비교, 위반, 가장_큰_위반}}, {예시: 확률}.

    학습 데이터가 적은 상황(연장, 큰 점수 차)에서 모델이 이상한 값을 내도 평균 지표에는 잘 안 드러나서 따로 본다.
    """
    grid = pd.DataFrame(list(itertools.product(range(1, 12), (0, 1), (0, 1, 2), (0, 1), (0, 1), (0, 1),
                                               range(-6, 7))), columns=FEATURES)
    g = pd.Series(model.predict_proba(grid)[:, 1], index=pd.MultiIndex.from_frame(grid))
    keys = list(g.index)
    rules = {}

    def check(name, pairs):
        diffs = np.array([b - a for a, b in pairs])  # 규칙상 b >= a 여야 한다
        bad = diffs < -1e-9
        rules[name] = {"비교": int(len(diffs)), "위반": int(bad.sum()),
                       "가장_큰_위반": round(float(-diffs[bad].min()), 4) if bad.any() else 0.0}

    check("점수 차↑ → 홈 승률↑", [(g[k], g[k[:-1] + (k[-1] + 1,)]) for k in keys if k[-1] < 6])
    pairs = []  # 주자가 한 명 늘면 공격팀(말이면 홈, 초면 원정)에 유리하다
    for k in keys:
        for i in (3, 4, 5):
            if k[i] == 0:
                more = k[:i] + (1,) + k[i + 1:]
                pairs.append((g[k], g[more]) if k[1] == 1 else (g[more], g[k]))
    check("주자↑ → 공격팀 유리", pairs)
    pairs = []  # 아웃이 늘면 공격팀에 불리하다
    for k in keys:
        if k[2] < 2:
            more = k[:2] + (k[2] + 1,) + k[3:]
            pairs.append((g[more], g[k]) if k[1] == 1 else (g[k], g[more]))
    check("아웃↑ → 공격팀 불리", pairs)
    check("앞선 채 이닝↑ → 홈 승률↑", [(g[k], g[(k[0] + 1,) + k[1:]]) for k in keys if k[0] < 11 and k[-1] > 0])
    examples = {"1회초 0:0": (1, 0, 0, 0, 0, 0, 0), "9회말 동점 무사 만루": (9, 1, 0, 1, 1, 1, 0),
                "9회말 1점 뒤 2사 주자 없음": (9, 1, 2, 0, 0, 0, -1), "9회초 3점 앞 2사": (9, 0, 2, 0, 0, 0, 3)}
    return rules, {name: round(float(g[k]), 3) for name, k in examples.items()}


def violations(rules):
    return sum(r["위반"] for r in rules.values())


def candidates():
    yield "markov", MarkovWinProb()
    yield "logistic", make_pipeline(FunctionTransformer(interactions), StandardScaler(), LogisticRegression())
    monotonic = [1 if f == "score_diff" else 0 for f in FEATURES]
    for leaves in (15, 31):
        yield f"hgb_leaves{leaves}", make_pipeline(
            ColumnTransformer([("f", "passthrough", FEATURES)]),
            HistGradientBoostingClassifier(learning_rate=0.05, max_iter=150, max_leaf_nodes=leaves,
                                           min_samples_leaf=500, monotonic_cst=monotonic,
                                           early_stopping=False, random_state=0))
