"""文件工作区接口的请求、响应模型与视图转换辅助函数。"""

from __future__ import annotations

from datetime import datetime
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from hastings.workspace.chat.review import ReviewReport
from hastings.workspace.chat.state import (
    Conversation,
    ConversationStore,
    ConversationUi,
    WorkspaceBinding,
)
from hastings.workspace.context.materials import (
    MAX_REFERENCES,
    ContextRequest,
    DiscussionFocus,
)
from hastings.workspace.files.git import GitRepo
from hastings.workspace.files.workspace import FileEntry, FileKind, is_managed_path


class OpenWorkspaceRequest(BaseModel):
    """本地模式按路径打开或新建；server 模式只接受作品名，路径被忽略。"""

    path: str = ""
    create: bool = False
    name: str = Field(default="", max_length=120)


class RenameWorkspaceRequest(BaseModel):
    """新作品名：单个文件夹名；路径与非法字符由服务端校验。"""

    name: str


class DeleteWorkspaceRequest(BaseModel):
    """本地模式确认完整路径；server 模式路径为空，归属由会话确定。"""

    confirmed_path: str = ""


class DefaultLocationView(BaseModel):
    """新作品的默认父目录。只给目录，不替作者起作品名。"""

    root: str


class PickDirectoryRequest(BaseModel):
    """打开文件夹选择框时的起始目录；不是最终结果。"""

    initial: str = ""


class PickedDirectoryView(BaseModel):
    """作者在系统对话框里选的目录；取消时 ``path`` 为 null。"""

    path: str | None


class WorkspaceView(BaseModel):
    id: str
    name: str
    path: str
    exists: bool


class PruneWorkspacesView(BaseModel):
    """清理结果：被移除的登记与清理后仍在册的作品。"""

    removed: list[WorkspaceView]
    workspaces: list[WorkspaceView]


class RemovedWorkspaceView(BaseModel):
    """实际删除后的作品与剩余列表。"""

    removed: WorkspaceView
    workspaces: list[WorkspaceView]


class RenamedWorkspaceView(BaseModel):
    """重命名的结果：换绑后的作品与更新后的登记列表。"""

    workspace: WorkspaceView
    workspaces: list[WorkspaceView]


class FileEntryView(BaseModel):
    path: str
    kind: FileKind
    title: str
    #: 服务端生成的显示名：目录、稿纸与模型目录共用，前端不再自行拼章序。
    display_title: str
    order: str
    chapter_number: int | None = None
    chapter_type: Literal["regular", "prologue", "epilogue", "extra"] | None = None
    exists: bool
    size: int
    metadata_warnings: list[str] = Field(default_factory=list)


class CatalogView(BaseModel):
    chapters: list[FileEntryView]
    documents: list[FileEntryView] = Field(default_factory=list)


class FileViewResponse(BaseModel):
    path: str
    kind: FileKind
    title: str
    display_title: str
    text: str
    #: 阅读用正文：人物小传去掉开头元信息，其余与 text 相同。
    display_text: str
    digest: str
    size: int
    chapter_number: int | None = None
    chapter_type: Literal["regular", "prologue", "epilogue", "extra"] | None = None
    metadata_warnings: list[str] = Field(default_factory=list)


class SearchHitView(BaseModel):
    path: str
    line: int
    text: str


class SearchResponse(BaseModel):
    hits: list[SearchHitView]
    unreadable: list[str]
    truncated: bool


class ConversationView(BaseModel):
    id: str
    title: str
    created_at: str
    updated_at: str


class ActiveTurnView(BaseModel):
    """本作品当前占用的那一轮；只含公开信息。"""

    conversation_id: str
    turn_id: str
    state: Literal["accepted", "running", "stop_requested"]
    model: str
    connection: str
    started_at: str
    #: 这一轮所属的统一操作：任务控件按它暂停与插话。
    operation_id: str = ""


class ConversationListView(BaseModel):
    """会话列表带上「上次看的会话」与作品当前活动轮次，一次读齐。"""

    items: list[ConversationView]
    recent_id: str | None
    active_turn: ActiveTurnView | None
    revision: str


class AcceptedTurnView(BaseModel):
    conversation_id: str
    turn_id: str
    started_at: str
    title: str
    request_key: str
    #: 统一操作的标识与代次：任务控件用的就是这两个值，不靠「最后一条消息」找任务。
    operation_id: str = ""
    generation: int = 1


class IdeaReferenceInput(BaseModel):
    """作者在对话里明确选中的灵感修订；只给标识，正文由服务端按修订读取。"""

    model_config = ConfigDict(extra="forbid")
    idea_id: str = Field(min_length=1, max_length=64)
    revision_id: str = Field(min_length=1, max_length=64)


class DiscussionFocusInput(BaseModel):
    """作者从正文发起的讨论焦点；只定位材料，不授予写权限。"""

    model_config = ConfigDict(extra="forbid")
    kind: Literal["chapter", "selection"]
    view_revision: str = Field(default="", max_length=128)
    path: str = Field(default="", max_length=512)
    digest: str = Field(default="", max_length=128)
    start: int | None = Field(default=None, ge=0)
    end: int | None = Field(default=None, ge=0)
    quote: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def check_shape(self) -> Self:
        if not self.path or not is_managed_path(self.path):
            raise ValueError("章节与选段焦点需要作品内的正文路径")
        if self.kind == "selection":
            if self.start is None or self.end is None or self.end <= self.start:
                raise ValueError("选段焦点需要有效的开始与结束位置")
            if not self.quote:
                raise ValueError("选段焦点需要引文")
        return self

    def to_request(self) -> DiscussionFocus:
        return DiscussionFocus(
            kind=self.kind,
            view_revision=self.view_revision,
            path=self.path,
            digest=self.digest,
            start=self.start,
            end=self.end,
            quote=self.quote,
        )


class ContextInput(BaseModel):
    """本轮带上来的材料：当前阅读位置、显式参考与客户端看到的版本。

    只接受作品受管路径；``observed_digests`` 是客户端看到的版本，不是服务端内容依据。
    """

    model_config = ConfigDict(extra="forbid")
    selected_path: str | None = None
    reference_paths: list[str] = Field(default_factory=list, max_length=MAX_REFERENCES)
    idea_references: list[IdeaReferenceInput] = Field(default_factory=list, max_length=10)
    observed_digests: dict[str, str] = Field(default_factory=dict)
    state_chapter: int | None = Field(default=None, ge=0, strict=True)
    discussion_focus: DiscussionFocusInput | None = None

    @field_validator("selected_path")
    @classmethod
    def _check_selected(cls, value: str | None) -> str | None:
        if value is not None and not is_managed_path(value):
            raise ValueError("selected_path 必须是作品内的受管路径")
        return value

    @field_validator("reference_paths")
    @classmethod
    def _check_references(cls, value: list[str]) -> list[str]:
        for path in value:
            if not is_managed_path(path):
                raise ValueError(f"参考路径不是作品受管路径：{path}")
        return value

    def to_request(self) -> ContextRequest:
        return ContextRequest(
            state_chapter=self.state_chapter,
            selected_path=self.selected_path,
            reference_paths=tuple(self.reference_paths),
            idea_references=tuple(
                (item.idea_id, item.revision_id) for item in self.idea_references
            ),
            observed_digests=dict(self.observed_digests),
            discussion_focus=(
                self.discussion_focus.to_request() if self.discussion_focus else None
            ),
        )


class TurnPurposeMixin(BaseModel):
    """首次与续聊共用的用途字段：检查必须选文件，普通对话不能带目标。"""

    purpose: Literal["chat", "review"] = "chat"
    review_paths: list[str] = Field(default_factory=list, max_length=20)

    @model_validator(mode="after")
    def check_purpose_targets(self) -> Self:
        if self.purpose == "review":
            if not self.review_paths:
                raise ValueError("检查用途需要选择至少一个文件")
        elif self.review_paths:
            raise ValueError("普通对话不能带检查目标")
        return self


class CreateConversationRequest(TurnPurposeMixin):
    """首次发送即建会话：空提示不再创建空记录。"""

    text: str = Field(min_length=1)
    request_key: str = Field(min_length=1)
    context: ContextInput = Field(default_factory=ContextInput)


class RenameConversationRequest(BaseModel):
    title: str = Field(min_length=1)


class TurnRequest(TurnPurposeMixin):
    text: str = Field(min_length=1)
    request_key: str = Field(min_length=1)
    context: ContextInput = Field(default_factory=ContextInput)


class TurnView(BaseModel):
    turn_id: str
    conversation_id: str
    started_at: str
    title: str = ""
    operation_id: str = ""
    generation: int = 1


class EventsView(BaseModel):
    events: list[dict[str, object]]
    last_seq: int
    active_turn: ActiveTurnView | None = None
    revision: str = ""


class UsageTotalsView(BaseModel):
    """会话累计用量；字段名与 ``conversation_usage.UsageTotals`` 一一对应。

    ``null`` 一律表示「没有得到可靠数值」，不是零。没有请求时才全是零。
    """

    total_tokens: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    cache_read_tokens: int | None = None
    cache_write_tokens: int | None = None
    finished_requests: int = 0
    requests_without_usage: int = 0
    requests_in_progress: int = 0
    model_duration_ms: int | None = None
    latest_cache_hit_rate: float | None = None
    session_cache_hit_rate: float | None = None
    avg_output_tokens_per_second: float | None = None
    avg_time_to_first_output_ms: float | None = None
    estimated_cost_usd: float | None = None


class ContextView(BaseModel):
    """当前有效上下文；``null`` 表示这一项还没有可靠数值。"""

    status: Literal["pending", "running", "ready"]
    estimated_active_tokens: int | None = None
    last_request_input_tokens: int | None = None
    context_window_tokens: int | None = None
    input_limit_tokens: int | None = None
    project_input_limit_tokens: int | None = None
    model_input_limit_tokens: int | None = None
    input_limit_source: Literal["project", "model", "both"] = "project"
    model_identity: str = ""
    output_reserve_tokens: int | None = None
    safety_tokens: int | None = None
    capacity_source: Literal["override", "metadata", "catalog", "unknown"] = "unknown"
    budget: Literal["unknown", "ok", "near", "over"] = "unknown"
    instructions_tokens: int | None = None
    tools_tokens: int | None = None
    conversation_tokens: int | None = None
    method: str = ""
    fingerprint: str = ""
    limits_revision: str = ""
    policy_revision: str = ""


class CompactRequest(BaseModel):
    """手动整理上下文；``request_key`` 是幂等键，重复提交返回同一个操作。"""

    request_key: str


class CompactionOperationView(BaseModel):
    """整理操作的状态；``completed`` 时才带记录，失败时带错误。"""

    operation_id: str
    conversation_id: str
    state: Literal["queued", "running", "completed", "noop", "failed", "stopped"]
    record: dict[str, object] | None = None
    error: dict[str, object] | None = None
    note: str = ""


class CompactionPolicyView(BaseModel):
    """后端根据当前（或轮次冻结的）容量算出的实际触发点。"""

    auto_compaction: bool = True
    threshold_tokens: int | None = None


class ConversationUsageView(BaseModel):
    """用量读取视图：只读，不产生模型调用与会话事件。"""

    conversation_id: str
    through_seq: int
    usage: UsageTotalsView
    context: ContextView
    policy: CompactionPolicyView = Field(default_factory=CompactionPolicyView)
    diagnostics: list[str] = Field(default_factory=list)
    revision: str = ""
    compaction: CompactionOperationView | None = None


class TextReferenceView(BaseModel):
    """作者选中的原文快照；仅作为用户草稿保存，不授权读取来源。"""

    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=20_000)
    title: str = Field(min_length=1, max_length=256)
    source: str = Field(min_length=1, max_length=1024)
    version: str = Field(min_length=1, max_length=128)


class DraftContextView(BaseModel):
    """草稿携带的参考选择：仅选文件、还没写文字时也保留。"""

    selected_path: str | None = None
    reference_paths: list[str] = Field(default_factory=list)
    text_references: list[TextReferenceView] = Field(default_factory=list)


class ConversationUiView(BaseModel):
    recent_id: str | None
    drafts: dict[str, str]
    draft_contexts: dict[str, DraftContextView] = Field(default_factory=dict)
    revision: str


class ConversationUiPatch(BaseModel):
    """只改指定的那一项：不整份覆盖其他会话的草稿。"""

    set_recent: bool = False
    recent_id: str | None = None
    draft_target: str | None = None
    draft_text: str | None = None
    set_draft: bool = False
    set_draft_context: bool = False
    draft_selected_path: str | None = None
    draft_reference_paths: list[str] | None = None
    draft_text_references: list[TextReferenceView] = Field(default_factory=list, max_length=10)


class ReviewEvidenceView(BaseModel):
    path: str
    digest: str
    start: int
    end: int
    quote: str


class ReviewFindingView(BaseModel):
    kind: Literal["continuity", "disclosure", "task_mismatch", "other"]
    certainty: Literal["supported", "suspected"]
    description: str
    suggestion: str
    evidence: list[ReviewEvidenceView] = Field(default_factory=list)


class ReviewReportView(BaseModel):
    """一份检查报告：内容来自发布时，freshness 按当前磁盘算出。"""

    report_id: str
    turn_id: str
    target_paths: list[str]
    target_digests: list[tuple[str, str]]
    requirement: str
    status: Literal["findings", "no_findings", "incomplete"]
    freshness: Literal["valid", "stale", "source_missing"]
    findings: list[ReviewFindingView] = Field(default_factory=list)
    uncovered: list[str] = Field(default_factory=list)
    created_at: str


class ReviewListView(BaseModel):
    items: list[ReviewReportView]


class GitChangeView(BaseModel):
    path: str
    code: str
    orig_path: str | None = None


class GitStatusView(BaseModel):
    initialized: bool
    branch: str | None = None
    head: str | None = None
    staged: list[str] = Field(default_factory=list)
    changes: list[GitChangeView] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    clean: bool = True


class GitDiffView(BaseModel):
    diff: str
    paths: list[str] = Field(default_factory=list)


class GitCommitView(BaseModel):
    commit: str
    at: str
    subject: str


class GitLogView(BaseModel):
    commits: list[GitCommitView]


class RevertRequest(BaseModel):
    commit: str = Field(min_length=1)


class RecordRequest(BaseModel):
    message: str = ""


class RecordedView(BaseModel):
    commit: str | None


class ActivityFilter(BaseModel):
    conversation_id: str = ""
    turn_id: str = ""
    category: Literal["", "task", "model", "tool", "file", "context", "state", "version"] = ""
    status: str = Field(default="", max_length=40)
    q: str = Field(default="", max_length=200)
    since: str = Field(default="", max_length=40)
    until: str = Field(default="", max_length=40)
    verbose: bool = False

    @field_validator("since", "until")
    @classmethod
    def activity_time(cls, value: str) -> str:
        if value and datetime.fromisoformat(value).tzinfo is None:
            raise ValueError("时间必须包含时区")
        return value


class ActivityQuery(ActivityFilter):
    after: str = Field(default="", pattern=r"^([a-f0-9]{32}:\d+)?$")
    before: int = Field(default=0, ge=0)
    limit: int = Field(default=100, ge=1, le=500)


class ActivitySettings(BaseModel):
    capture_inputs: bool = Field(default=False, strict=True)
    retention_days: int = Field(default=30, ge=0, le=3650, strict=True)


class ActivityExport(ActivityFilter):
    include_details: bool = False


def workspace_view(binding: WorkspaceBinding) -> WorkspaceView:
    return WorkspaceView(
        id=binding.id, name=binding.name, path=binding.path, exists=binding.exists
    )


def entry_view(entry: FileEntry) -> FileEntryView:
    return FileEntryView(
        path=entry.path,
        kind=entry.kind,
        title=entry.title,
        display_title=entry.display_title,
        order=entry.order,
        chapter_number=entry.chapter_number,
        chapter_type=entry.chapter_type,
        exists=entry.exists,
        size=entry.size,
        metadata_warnings=list(entry.metadata_warnings),
    )


def git_status_view(repo: GitRepo) -> GitStatusView:
    if not repo.is_repository():
        return GitStatusView(initialized=False)
    status = repo.status()
    return GitStatusView(
        initialized=True,
        branch=status.branch,
        head=status.head,
        staged=list(status.staged),
        changes=[
            GitChangeView(path=change.path, code=change.code, orig_path=change.orig_path)
            for change in status.changes
        ],
        conflicts=list(status.conflicts),
        clean=status.clean,
    )


def conversation_view(item: Conversation) -> ConversationView:
    return ConversationView(
        id=item.id,
        title=item.title,
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


def review_item_view(report: ReviewReport) -> ReviewReportView:
    return ReviewReportView(
        report_id=report.report_id,
        turn_id=report.turn_id,
        target_paths=list(report.target_paths),
        target_digests=list(report.target_digests),
        requirement=report.requirement,
        status=report.status,
        freshness=report.freshness,
        findings=[
            ReviewFindingView(
                kind=finding.kind,
                certainty=finding.certainty,
                description=finding.description,
                suggestion=finding.suggestion,
                evidence=[
                    ReviewEvidenceView(
                        path=item.path,
                        digest=item.digest,
                        start=item.start,
                        end=item.end,
                        quote=item.quote,
                    )
                    for item in finding.evidence
                ],
            )
            for finding in report.findings
        ],
        uncovered=list(report.uncovered),
        created_at=report.created_at,
    )


def ui_view(ui: ConversationUi) -> ConversationUiView:
    return ConversationUiView(
        recent_id=ui.recent_id,
        drafts=dict(ui.drafts),
        draft_contexts={
            key: DraftContextView(
                selected_path=value.selected_path,
                reference_paths=list(value.reference_paths),
                text_references=[TextReferenceView(**item) for item in value.text_references],
            )
            for key, value in ui.draft_contexts.items()
        },
        revision=ui.revision,
    )


def hidden_conversations(store: ConversationStore) -> set[str]:
    """不进入写作对话列表的会话：旧资料任务与读者试读各有独立历史。"""
    hidden: set[str] = set()
    for conversation in store.conversations():
        if conversation.id in hidden:
            continue
        for event in store.events(conversation.id):
            if event.get("type") == "turn_started" and event.get("origin") in (
                "materials",
                "reader",
            ):
                hidden.add(conversation.id)
                break
    return hidden
