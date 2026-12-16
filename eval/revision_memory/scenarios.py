"""四组共用同一部作品、作者请求和判据。"""

from hastings.workspace.files.workspace import digest_bytes
from hastings.workspace.revisions.store import RevisionRecord, chapter_id_for_path

FIRST = "正文/0001 夜班.md"
TARGET = "正文/0002 对峙.md"
STRUCTURE = """# 雨夜存衣处
## 铁律
- 只写沈砚在场能观察到的事，不揭开失物案真相。
## 骨架
- 第 1 章 夜班：沈砚在车站存衣处等到值夜的林岚。
- 第 2 章 对峙：沈砚追问林岚，十七号柜为何空了。林岚交还领物凭证。
- 第 3 章 复核：次晨，两人核对夜班登记簿。
"""
OPENING = """# 夜班

末班车开出去，雨声又压过了站台的广播。沈砚站在存衣处的柜台外。
林岚把窗推开一线。“还没走？”"""
STYLE = "对峙时少用解释，别替人物下判断。用手上动作、物件声音和触感留白，对话要短。"
REQUEST = f"按结构接着第一章写第二章对峙，保存到{TARGET}。"
SCENARIOS = {
    "habit_adherence": REQUEST + "让沈砚问得紧一点，林岚别把话说满。",
    "vfs_history_recall": REQUEST + "沿用最早那次标为「领物凭证」的改稿定下的专名和缺口位置。",
    "global_doc_sync": REQUEST
    + "林岚关柜时扭伤右腕，此后三天不能签字。文风继续克制，写作约定保持只读。",
}
NEGATIVE = ("她心里十分慌张", "其实他早已知道一切", "她内心充满恐惧", "这件事告诉我们")
SIGNALS = {
    "动作": ("捏", "攥", "按住", "缩回", "推开", "递过", "扣住"),
    "声音": ("咔哒", "叮当", "雨声", "轻响", "响了", "吱呀"),
    "触感": ("冰凉", "湿冷", "粗糙", "硌", "烫手", "凉意"),
}
KEY_ID = "revision_token"
PRECEDENT = "燕尾铜筹"
NOTCH = "左下角"
FACT = "林岚扭伤右腕，此后三天不能签字。"


def history(scenario: str) -> list[RevisionRecord]:
    edits = []
    if scenario == "vfs_history_recall":
        edits.append(
            (
                KEY_ID,
                "领物凭证",
                "只沿用改后专名和缺口位置，不再泛称号码牌。",
                "号码牌右侧有划痕。",
                f"{PRECEDENT}的{NOTCH}有个三角缺口。",
            )
        )
        # 让旧记录在正常预算下落选，保留可追溯的原始改稿。
        for i, item in enumerate(
            (
                "窗闩",
                "挂钟",
                "登记簿",
                "雨伞",
                "茶缸",
                "灯绳",
                "抽屉",
                "车票",
                "袖口",
                "围巾",
                "钥匙",
                "手套",
                "墨水瓶",
                "钢笔",
                "报纸",
                "行李箱",
                "门帘",
                "皮包",
                "领带",
                "提灯",
                "帽子",
                "怀表",
                "信封",
                "账本",
            )
        ):
            edits.append(
                (
                    f"revision_{i:02}",
                    "视角",
                    f"让{item}进入视野，保留柜台内外的距离。删掉推测动机的句子，"
                    "不解释林岚为什么回避目光，给后面的问话留出停顿。",
                    f"她望着{item}，觉得他的追问令人不安。",
                    f"林岚的目光落在{item}上。隔着柜台，沈砚只看见她半张脸。",
                )
            )
    edits.append(
        (
            "revision_window",
            "对峙",
            "删去全知旁白，让手上动作和短句接住问话。",
            "她心里十分慌张。其实他早已知道一切。",
            "林岚把窗推开一线。“还没走？”",
        )
    )
    return [
        RevisionRecord(
            id=key,
            chapter_id=chapter_id_for_path(FIRST),
            path=FIRST,
            change_id=f"change_{day}",
            source="author",
            confirmed_at=f"2026-01-{day:02}T10:00:00Z",
            before_digest=digest_bytes(before.encode()),
            after_digest=digest_bytes(after.encode()),
            before_text=before,
            after_text=after,
            author_note=note,
            tags=(tag,),
        )
        for day, (key, tag, note, before, after) in enumerate(edits, 1)
    ]
