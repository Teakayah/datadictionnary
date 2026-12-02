from __future__ import annotations
"""Pipelines tab UI — list, run, monitor, cancel pipeline runs.

Three render points:
- ``render_pipelines_page``        — the /pipelines tab itself.
- ``_render_admin_pipelines_section`` — the pipeline-definitions block on the
  admin page (CRUD + create dialog).
- ``_show_pipeline_create_dialog`` — modal used by the admin section.

Backend logic (start / poll / cancel) lives in src/pipelines.py — this
module is rendering only.
"""


import html as _html
import logging

import streamlit as st
from src.ui.cards._shared import _render_empty_state

from src.auth import is_admin, is_pipeline_user
from src.i18n import t
from src.pipelines import (
    BACKENDS,
    cancel_run,
    PipelineDefParams,
    create_pipeline_def,
    delete_pipeline_def,
    get_active_run,
    get_pipelines,
    poll_run_status,
    trigger_pipeline,
)


_BACKEND_COLOR = {
    "databricks": "var(--accent)",
    "adf":        "var(--deepblue)",
    "ado":        "var(--forest)",
}

_STATUS_SUCCESS = frozenset({"SUCCESS", "Succeeded", "succeeded"})
_STATUS_FAILED  = frozenset({"FAILED", "Failed", "failed",
                             "INTERNAL_ERROR", "TIMEDOUT",
                             "CANCELED", "Cancelled", "canceled"})


@st.dialog(t("pipelines.confirm_delete_title"))
def _show_delete_pipeline_dialog(pipeline_id: str):
    st.write(t("pipelines.confirm_delete_prompt"))
    _s, _c = st.columns(2)
    with _s:
        if st.button(t("pipelines.confirm_delete_button"), help=t("help.btn_confirm_delete_pipeline"), type="primary", use_container_width=True):
            with st.spinner(t("common.deleting")):
                delete_pipeline_def(pipeline_id)
                st.toast(t("common.deleted"))
            st.rerun()
    with _c:
        if st.button(t("common.cancel"), help=t("help.btn_common_cancel"), use_container_width=True):
            st.rerun()


def _pipeline_status_color(status: str) -> str:
    if status in _STATUS_SUCCESS:
        return "var(--forest)"
    if status in _STATUS_FAILED:
        return "var(--accent)"
    return "var(--ochre)"


@st.dialog(t("pipelines.create_title"), width="large")
def _show_pipeline_create_dialog():
    backend_opts = list(BACKENDS)
    sel_label = st.radio(
        t("pipelines.backend"), options=backend_opts, format_func=lambda x: t(f"pipelines.backend_{x}"), horizontal=True, key="pl_create_backend",
    )
    backend = sel_label

    title = st.text_input(t("pipelines.field_title"), placeholder=t("pipelines.field_title_placeholder"), max_chars=120, key="pl_create_title")
    desc  = st.text_area(t("pipelines.field_desc"), placeholder=t("pipelines.field_desc_placeholder"), max_chars=300, height=80, key="pl_create_desc")

    db_job_id = adf_sub = adf_rg = adf_fact = adf_pipe = ado_org = ado_proj = ado_pid = None
    if backend == "databricks":
        db_job_id = st.text_input(t("pipelines.field_job_id"), placeholder=t("pipelines.field_job_id_placeholder"), key="pl_db_job")
    elif backend == "adf":
        adf_sub  = st.text_input(t("pipelines.field_adf_sub"),  placeholder=t("pipelines.field_adf_sub_placeholder"), key="pl_adf_sub")
        adf_rg   = st.text_input(t("pipelines.field_adf_rg"),   placeholder=t("pipelines.field_adf_rg_placeholder"), key="pl_adf_rg")
        adf_fact = st.text_input(t("pipelines.field_adf_fact"), placeholder=t("pipelines.field_adf_fact_placeholder"), key="pl_adf_fact")
        adf_pipe = st.text_input(t("pipelines.field_adf_pipe"), placeholder=t("pipelines.field_adf_pipe_placeholder"), key="pl_adf_pipe")
    elif backend == "ado":
        ado_org  = st.text_input(t("pipelines.field_ado_org"),  placeholder=t("pipelines.field_ado_org_placeholder"), key="pl_ado_org")
        ado_proj = st.text_input(t("pipelines.field_ado_proj"), placeholder=t("pipelines.field_ado_proj_placeholder"), key="pl_ado_proj")
        ado_pid  = st.text_input(t("pipelines.field_ado_pid"),  placeholder=t("pipelines.field_ado_pid_placeholder"), key="pl_ado_pid")

    _s, _c = st.columns(2)
    with _s:
        if st.button(t("common.save"), help=t("help.btn_common_save"), type="primary", use_container_width=True, key="pl_save"):
            with st.spinner(t("common.saving")):
                if not title.strip():
                    st.error(t("pipelines.error_title"))
                    return
                actor = st.session_state.get("user_email", "admin")
                create_pipeline_def(PipelineDefParams(
                    title=title.strip(),
                    description=(desc or "").strip(),
                    backend=backend,
                    databricks_job_id=db_job_id,
                    adf_subscription_id=adf_sub,
                    adf_resource_group=adf_rg,
                    adf_factory_name=adf_fact,
                    adf_pipeline_name=adf_pipe,
                    ado_organization=ado_org,
                    ado_project=ado_proj,
                    ado_pipeline_id=ado_pid,
                    created_by=actor,
                ))
                st.toast(t("common.saved"))
                st.rerun()
    with _c:
        if st.button(t("common.cancel"), help=t("help.btn_common_cancel"), use_container_width=True, key="pl_cancel"):
            st.rerun()


def _render_admin_pipelines_section():
    _h, _btn = st.columns([9, 1], gap="small")
    with _h:
        st.markdown(
            f'<div class="dd-section-header" style="margin-top:32px;">'
            f'<span class="dd-eyebrow">§ {t("pipelines.admin_title")}</span>'
            f'</div>',
            unsafe_allow_html=True,
        )
    with _btn:
        st.markdown("<div style='margin-top:28px'></div>", unsafe_allow_html=True)
        if st.button("＋", key="pl_admin_new", help=t("pipelines.new_pipeline"), use_container_width=True):
            _show_pipeline_create_dialog()

    pipelines = get_pipelines()
    if not pipelines:
        _render_empty_state("⚙️", t("pipelines.no_pipelines"))
        return

    for pl in pipelines:
        color = _BACKEND_COLOR.get(pl["backend"], "var(--ink-40)")
        lbl   = t(f"pipelines.backend_{pl['backend']}")
        row_html = (
            f'<div style="border-left:3px solid {color};padding:8px 12px;'
            f'background:var(--paper-deep);border-radius:0 4px 4px 0;">'
            f'<span style="font-family:var(--font-mono);font-size:10px;text-transform:uppercase;'
            f'color:{color};letter-spacing:.08em;">{_html.escape(lbl)}</span>'
            f'<span style="font-family:var(--font-sans);font-size:14px;color:var(--ink);margin-left:10px;">'
            f'{_html.escape(pl["title"])}</span>'
            f'</div>'
        )
        _row, _del = st.columns([11, 1], gap="small")
        with _row:
            st.markdown(row_html, unsafe_allow_html=True)
        with _del:
            st.markdown("<div style='margin-top:4px'></div>", unsafe_allow_html=True)
            if st.button(
                "✕", key=f"pl_del_{pl['pipeline_id']}",
                help=t("pipelines.delete"), use_container_width=True,
            ):
                _show_delete_pipeline_dialog(pl["pipeline_id"])


def _render_pipelines_list(pipelines: list[dict], actor: str) -> bool:
    """Render pipeline cards and return True when any pipeline run is active."""
    _any_active = False
    active_runs = {pl["pipeline_id"]: get_active_run(pl["pipeline_id"]) for pl in pipelines}

    # Pre-poll statuses concurrently for active runs
    runs_to_poll = [(pl, active_runs[pl["pipeline_id"]]) for pl in pipelines if active_runs[pl["pipeline_id"]]]
    polled_results = {}
    if runs_to_poll:
        from concurrent.futures import ThreadPoolExecutor
        from streamlit.runtime.scriptrunner import add_script_run_ctx, get_script_run_ctx

        # ⚡ Bolt: Always inject the Streamlit context into newly spawned background threads
        ctx = get_script_run_ctx()
        with ThreadPoolExecutor(max_workers=10) as executor:
            # list of results matches runs_to_poll
            def _poll_with_ctx(pair):
                import threading
                add_script_run_ctx(threading.current_thread(), ctx)
                return poll_run_status(pair[0], pair[1])
            results = list(executor.map(_poll_with_ctx, runs_to_poll))
            for (pl, _), res in zip(runs_to_poll, results):
                polled_results[pl["pipeline_id"]] = res

    for pl in pipelines:
        pid    = pl["pipeline_id"]
        color  = _BACKEND_COLOR.get(pl["backend"], "var(--ink-40)")
        blabel = t(f"pipelines.backend_{pl['backend']}")
        run    = active_runs[pid]

        with st.container():
            _pl_desc_html = (
                f'<div style="font-family:var(--font-sans);font-size:13px;'
                f'color:var(--ink-60);margin-top:4px;">{_html.escape(pl["description"])}</div>'
            ) if pl.get("description") else ""
            st.markdown(
                f'<div style="border-left:3px solid {color};padding:12px 16px;'
                f'background:var(--paper-deep);border-radius:0 4px 4px 0;margin-bottom:8px;">'
                f'<span style="font-family:var(--font-mono);font-size:10px;text-transform:uppercase;'
                f'color:{color};letter-spacing:.08em;">{_html.escape(blabel)}</span>'
                f'<div style="font-family:var(--font-display);font-size:20px;color:var(--ink);margin-top:2px;">'
                f'{_html.escape(pl["title"])}</div>'
                f'{_pl_desc_html}'
                f'</div>',
                unsafe_allow_html=True,
            )

            if run:
                result = polled_results[pid]
                status   = result["status"]
                progress = result["progress"] / 100.0
                message  = result["message"]
                is_term  = result["is_terminal"]
                if not is_term:
                    _any_active = True
                st_color = _pipeline_status_color(status)

                st.progress(progress, text="")
                _stat_col, _stop_col = st.columns([8, 2], gap="small")
                with _stat_col:
                    from src.i18n import format_date
                    triggered_str = format_date(run["triggered_at"])
                    _msg_html = (
                        f'<div style="color:var(--ink-60);margin-top:2px;">{_html.escape(message)}</div>'
                    ) if message else ""
                    st.markdown(
                        f'<div style="font-family:var(--font-mono);font-size:11px;">'
                        f'<span style="color:{st_color};">{_html.escape(str(status))}</span>'
                        f'<span style="color:var(--ink-40);margin-left:10px;">'
                        f'{_html.escape(t("pipelines.started_by", user=run.get("triggered_by", "?"), date=triggered_str))}</span>'
                        f'{_msg_html}'
                        f'</div>',
                        unsafe_allow_html=True,
                    )
                with _stop_col:
                    if not is_term and st.button(
                        t("pipelines.stop"), key=f"pl_stop_{pid}",
                        help=t("pipelines.stop_help"),
                        type="primary", use_container_width=True,
                    ):
                        with st.spinner(t("pipelines.stopping")):
                            try:
                                cancel_run(pl, run)
                                st.toast(t("pipelines.stopped"))
                                st.rerun()
                            except Exception as _e:
                                logging.error("Pipeline action failed: %s", _e, exc_info=True)
                                # Security: do not expose internal error details to UI
                                st.error(t("pipelines.stop_error"))

            else:
                if st.button(
                    t("pipelines.start"), key=f"pl_start_{pid}",
                    help=t("pipelines.start_help"),
                    type="primary", use_container_width=False,
                ):
                    with st.spinner(t("pipelines.starting")):
                        try:
                            trigger_pipeline(pl, actor)
                            st.toast(t("pipelines.started"))
                            st.rerun()
                        except Exception as _e:
                            logging.error("Pipeline action failed: %s", _e, exc_info=True)
                            # Security: do not expose internal error details to UI
                            st.error(t("pipelines.start_error"))

            st.markdown("<div style='margin-bottom:16px'></div>", unsafe_allow_html=True)

    return _any_active


@st.fragment(run_every=3)
def _render_pipelines_polling_fragment(pipelines: list[dict], actor: str) -> None:
    """Native Streamlit auto-refresh fragment while a pipeline run is active."""
    was_active = st.session_state.get("_pl_polling_active", False)
    still_active = _render_pipelines_list(pipelines, actor)
    st.session_state["_pl_polling_active"] = still_active
    if was_active and not still_active:
        st.rerun()


def render_pipelines_page():
    from src.config import pipelines_enabled
    if not pipelines_enabled() or (not is_pipeline_user() and not is_admin()):
        st.error(t("pipelines.access_denied"))
        st.stop()

    st.markdown(f'''
    <div class="dd-search-hero">
      <div class="dd-eyebrow">{t("pipelines.eyebrow")}</div>
      <h1>{t("pipelines.hero_title")}</h1>
      <p class="lead">{t("pipelines.hero_subtitle")}</p>
    </div>
    ''', unsafe_allow_html=True)

    with st.expander(t("help.pipelines_expander")):
        st.markdown(t("help.pipelines_content"))

    pipelines = get_pipelines()
    if not pipelines:
        _render_empty_state("⚡", t("pipelines.no_pipelines"))
        return

    actor = st.session_state.get("user_email", "user")
    has_active = any(get_active_run(pl["pipeline_id"]) for pl in pipelines)
    if has_active:
        _render_pipelines_polling_fragment(pipelines, actor)
    else:
        _render_pipelines_list(pipelines, actor)
