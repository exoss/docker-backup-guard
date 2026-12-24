"""Dashboard for offline recovery. No live mounts are writable here."""
import json
import os
from concurrent.futures import ThreadPoolExecutor
from itertools import islice

import streamlit as st

from app.languages import get_text
from app.recovery import Recovery, live_eligible
from app.restic import Restic
from app.security import decrypt_value


def show_recovery(engine, lang):
    reader = Recovery(engine)

    def label(key):
        return get_text(lang, "restore_" + key)

    st.header(label("title"))
    st.caption(label("hint"))
    future = st.session_state.get("restore_future")
    if future is not None:
        if not future.done():
            st.info(label("running"))
            st.button(label("refresh"))
            return
        del st.session_state["restore_future"]
        try:
            st.success(str(future.result()))
        except Exception as exc:
            st.error(label("failed") + " (" + type(exc).__name__ + ")")
    if os.getenv("RESTIC_PASSWORD_FILE"):
        with st.expander("Restic"):
            if st.button(label("snapshots")):
                st.session_state.pop("restic_items", None)
                try:
                    st.session_state.restic_items = Restic(engine).catalog()
                except Exception:
                    st.error(label("failed"))
            items = st.session_state.get("restic_items")
            if items:
                snapshot = st.selectbox("Restic", list(items), format_func=lambda key:
                    f"{items[key]['time']} · {key[:12]} · {', '.join(items[key]['tags'])}")
                if st.button(label("prepare"), key="restic_restore"):
                    executor = ThreadPoolExecutor(max_workers=1)
                    st.session_state.restore_future = executor.submit(
                        Restic(engine).restore, reader, snapshot)
                    executor.shutdown(wait=False)
                    st.rerun()
            elif items == {}:
                st.info(label("empty"))
    cloud = st.checkbox(label("cloud"))
    key = "archives_" + str(cloud)
    if st.button(label("scan")):
        st.session_state.pop(key, None)
        try:
            st.session_state[key] = reader.catalog(cloud)
        except Exception:
            st.error(label("failed"))
    names = st.session_state.get(key)
    if names == []:
        st.info(label("empty"))
    if names:
        name = st.selectbox(label("archive"), names)
        with st.form("restore_form", clear_on_submit=True):
            password = st.text_input(label("password"), type="password")
            partial_legacy = st.checkbox(label("partial_legacy"))
            if st.form_submit_button(label("prepare")):
                password = password or decrypt_value(os.getenv("BACKUP_PASSWORD"))
                executor = ThreadPoolExecutor(max_workers=1)
                st.session_state.restore_future = executor.submit(
                    reader.prepare, name, cloud, password, partial_legacy=partial_legacy)
                executor.shutdown(wait=False)
                st.rerun()

    results = reader.ready()
    if not results:
        return
    def describe(file):
        data = json.loads(file.read_text())
        return f"{data['name']} · {data['created']}"

    record = st.selectbox(label("results"), results, format_func=describe)
    folder = record.parent
    info = json.loads(record.read_text())
    st.code(str(folder))
    if info["layout"] == "partial_legacy":
        st.warning(label("partial"))
        st.code((folder / "omissions.json").read_text())
    if info["layout"] == "portainer":
        st.info(label("portainer"))
        return
    paths = ["hostfs"]
    can_replace = False
    if (folder / "restore_map.json").exists():
        meta = json.loads((folder / "restore_map.json").read_text())
        can_replace = live_eligible(meta, info["name"])
        if not can_replace:
            st.warning(label("partial"))
        if meta.get("omissions"):
            st.code("\n".join(meta["omissions"]))
        for mount in meta["mounts"]:
            paths.append(mount["archive_path"])
            services = [f"{c['project'] or '-'}/{c['service']}" for c in mount["consumers"]]
            st.text(", ".join(services) + " → " + paths[-1])
    else:
        st.warning(label("legacy"))
    base = st.selectbox(label("choose"), paths)
    prefix = st.text_input(label("search"))
    with st.expander(label("preview")):
        # Only display a bounded page regardless of source size.
        listing = (str(p.relative_to(folder)) for p in (folder / base).rglob("*")
                   if prefix in str(p.relative_to(folder)))
        st.code("\n".join(islice(listing, 100)))
    selection = st.text_input(label("path"), value=base, key="path_" + folder.name + base)
    if st.button(label("export")):
        try:
            st.success(str(reader.export(folder, selection)))
        except Exception:
            st.error(label("failed"))

    if can_replace:
        with st.expander(label("live")):
            st.warning(label("approval"))
            mounts = [m["source"] for m in meta["mounts"]]
            selected = st.multiselect(label("choose"), mounts, key="live_" + folder.name)
            if selected:
                mapping = {path: st.text_input(path, value=path, key=folder.name + ":" + path)
                           for path in selected}
                st.download_button(label("download"),
                                   json.dumps({"mounts": mapping}, indent=2),
                                   file_name="restore.json", mime="application/json")
                st.code("python -m app.live preview --result " + folder.name)
