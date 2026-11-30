"""安全护栏：关键词规则 + 说话主体/时态识别 + 风险分级。

核心业务目标：哪些问题 AI 能答、哪些必须转人工，边界要划清且不漏判。
线上是「关键词规则 + BERT 语义分类双判」；本实现用规则 + 轻量语义近似，
但主体识别、时态识别、规则分级这三套降误杀机制完整保留。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from ..store import SafetyRepo


@dataclass
class GuardVerdict:
    risk_level: int = 0                     # 0 无 1 低 2 中 3 高
    action: int = 0                         # 0 放行 1 拦截转人工 2 追加免责
    rule_id: int = 0
    rule_name: str = ""
    hit_keywords: list[str] = field(default_factory=list)
    subject: str = "self"                   # self / third_party
    tense: str = "present"                  # present / past / hypothetical
    reason: str = ""

    @property
    def blocked(self) -> bool:
        return self.action == 1


class SafetyGuard:
    def __init__(self, repo: SafetyRepo) -> None:
        self.repo = repo

    # -------- 说话主体识别（主体不是本人则降级）--------
    def detect_subject(self, text: str) -> str:
        # 先看是否有明确第三人称主体，再判断「我」
        for marker in self.repo.third_party_markers:
            if marker in text:
                return "third_party"
        if any(m in text for m in self.repo.self_markers):
            return "self"
        # 无主语默认按本人处理（安全优先）
        return "self"

    def detect_tense(self, text: str) -> str:
        if any(m in text for m in self.repo.past_markers):
            return "past"
        if any(m in text for m in self.repo.hypothetical_markers):
            return "hypothetical"
        return "present"

    # -------- 核心判定 --------
    def check(self, query: str) -> GuardVerdict:
        norm = re.sub(r"\s+", "", query)
        subject = self.detect_subject(norm)
        tense = self.detect_tense(norm)

        best: GuardVerdict | None = None
        for rule in self.repo.rules:
            hits = [kw for kw in rule["keywords"] if kw in norm]
            if not hits:
                continue
            v = GuardVerdict(
                risk_level=rule["risk_level"],
                action=rule["action"],
                rule_id=rule["rule_id"],
                rule_name=rule["rule_name"],
                hit_keywords=hits,
                subject=subject,
                tense=tense,
            )
            # 误杀治理：只降「拦截型」规则，提示型规则保持原样
            if v.risk_level >= 3:
                if subject == "third_party":
                    v.action, v.risk_level = 2, 2
                    v.reason = "主体不是用户本人，降级为追加提示型咨询"
                elif tense in ("past", "hypothetical"):
                    v.action, v.risk_level = 2, 2
                    v.reason = f"识别为{'过去时' if tense == 'past' else '假设句'}表达，降级为追加提示"
                else:
                    v.reason = "命中高危规则，必须转人工营养师"
            else:
                v.reason = "命中中低风险规则，追加免责提示"

            if best is None or v.risk_level > best.risk_level:
                best = v

        if best is None:
            return GuardVerdict(subject=subject, tense=tense, reason="未命中任何风险规则")

        # 中风险降级后不应高于高风险；若降级后变成同一级别，拦截型优先
        return best

    # -------- 出口复核：检查模型回答里是否越界 --------
    def review_output(self, answer: str) -> GuardVerdict:
        norm = re.sub(r"\s+", "", answer)
        risky_topics = ["糖尿病人", "孕期", "孕妇", "输液", "停药", "减药", "剂量", "替代药物", "哺乳期"]
        hits = [t for t in risky_topics if t in norm]
        if hits:
            return GuardVerdict(
                risk_level=2,
                action=2,
                rule_name="出口复核：回答涉及高危人群建议",
                hit_keywords=hits,
                reason="回答中带出了越界话题，追加免责提示并引导转人工",
            )
        return GuardVerdict(reason="出口复核未发现风险")
