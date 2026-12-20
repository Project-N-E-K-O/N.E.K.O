"""Single-utterance advisory routing, used only by the GPT-Live transport."""

INSTRUCTIONS = "按当前话语的真实意图分类。保留否定、条件、改口，区分引述、假设、倾诉与请求。只分类，不授权。"
OPTIONS = {
    "chat": "聊天、常识或无需行动。",
    "state": "读取当前状态或计时。",
    "memory": "回忆个人往事或偏好。",
    "knowledge": "查本地资料库。",
    "progress": "查询已委托的任务。",
    "task": "明确要求操作、联网或研究。",
    "clarify": "想做事但信息不足。",
}
