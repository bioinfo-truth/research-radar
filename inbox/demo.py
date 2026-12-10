"""Public demo topic and a held-out checklist, kept separate from query terms."""

DEMO = {
    "name": "淡水入侵贻贝的环境 DNA 监测",
    "scope": "淡水、港湾或压载水中斑马贻贝和斑驴贻贝的环境 DNA 检测与监测。",
    "criteria": "收录目标贻贝的水体 eDNA 检测、定量、现场监测或方法验证。略过仅研究其他物种、无水体监测或仅在背景中提到目标物种的论文。",
    "query": '("environmental DNA"[tiab] OR eDNA[tiab]) AND (Dreissena[tiab] OR dreissenid*[tiab] OR "zebra mussel"[tiab] OR "quagga mussel"[tiab])',
    "start": "2015-01-01",
    "end": "2025-12-31",
}
