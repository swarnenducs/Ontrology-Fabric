"""Build the services once per process (the REST app holds one ``Services``)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from nl2sql_api.config import Settings
from nl2sql_api.graph.workflow import Workflow, workflow_from_settings
from nl2sql_api.services.admin_service import AdminService
from nl2sql_api.services.chat_service import ChatService
from nl2sql_api.services.context_service import SummaryJobs, SummaryService
from nl2sql_api.services.history_service import HistoryService

EvalRunner = Callable[[], dict[str, Any]]  # the golden eval (Phase 13): returns its metrics
_UNSET: Any = object()  # default: attach the root eval/ suite when present (production create_app)


@dataclass
class Services:
    settings: Settings
    workflow: Workflow
    summaries: SummaryService
    jobs: SummaryJobs
    history: HistoryService
    chat: ChatService
    admin: AdminService
    eval_runner: EvalRunner | None = None

    def start(self) -> None:
        """Pick up summary jobs left by a previous process, then keep sweeping (SUM-08, SUM-23).

        An unmigrated context store stops startup here with the fix ("run `alembic upgrade head`"), not with
        the sweep's SQL error."""
        from nl2sql_api.db.migrate import check_schema_current

        with self.admin.sessions() as db:
            check_schema_current(db.get_bind())
        self.jobs.sweep()
        self.jobs.start()

    def stop(self) -> None:
        self.jobs.stop()


def build_services(settings: Settings, *, llm=None, mcp=None, workflow: Workflow | None = None,
                   summaries: SummaryService | None = None,
                   eval_runner: EvalRunner | None | Any = _UNSET) -> Services:
    from nl2sql_api.db.context_engine import session_factory
    from nl2sql_api.graph.results import ResultStore
    from nl2sql_api.prompts.runner import runner_from_settings

    sessions = session_factory(settings)
    llm = llm or runner_from_settings(settings)
    results_root = settings.resolve(settings.RESULTS_DIR)
    summaries = summaries or SummaryService(settings, sessions, llm, ResultStore(results_root))
    workflow = workflow or workflow_from_settings(settings, llm=llm, mcp=mcp, summaries=summaries)
    jobs = SummaryJobs(summaries, workers=settings.SUMMARY_JOB_WORKERS)
    history = HistoryService(settings, sessions, on_new_session=jobs.on_new_session)
    chat = ChatService(settings, sessions, workflow, history, summaries)
    admin = AdminService(settings, sessions, workflow.deps.mcp, workflow.graph.checkpointer, results_root)
    if eval_runner is _UNSET:
        from nl2sql_api.services.eval_bridge import try_build_eval_runner

        eval_runner = try_build_eval_runner(settings, workflow)
    return Services(settings, workflow, summaries, jobs, history, chat, admin, eval_runner)
