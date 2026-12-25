import json
from pathlib import Path

from docx import Document
from sqlalchemy.orm import Session

from app.config import settings
from app.models import (
    AcceptanceDoc,
    ChecklistItem,
    ExternalApi,
    FlowChart,
    GitRepo,
    Module,
    Project,
    Requirement,
    RequirementItem,
    RuntimeDependency,
    TraceLink,
)


def _latest_snapshot_ids(db: Session, project_id: int) -> list[int]:
    repos = db.query(GitRepo).filter(GitRepo.project_id == project_id).all()
    return [repo.last_snapshot_id for repo in repos if repo.last_snapshot_id]


def _modules(db: Session, project_id: int) -> list[Module]:
    snap_ids = _latest_snapshot_ids(db, project_id)
    return (
        db.query(Module)
        .filter(Module.project_id == project_id, Module.snapshot_id.in_(snap_ids or [-1]), Module.ignored.is_(False))
        .order_by(Module.id.desc())
        .all()
    )


def build_markdown(db: Session, project: Project, doc_type: str, requirement: Requirement | None) -> tuple[str, list[dict]]:
    modules = _modules(db, project.id)
    traces = []
    lines = [f"# {project.name} {doc_type}", ""]
    if doc_type == "部署手册":
        lines += ["## 依赖组件", ""]
        deps = db.query(RuntimeDependency).filter(RuntimeDependency.snapshot_id.in_(_latest_snapshot_ids(db, project.id) or [-1])).all()
        for dep in deps:
            extra = json.loads(dep.extra or "{}") if dep.extra else {}
            service = extra.get("service") or "未标注服务"
            profile = extra.get("profile") or "未标注环境"
            lines.append(f"- {service} / {profile} / {dep.kind}：{dep.purpose}；主机 {dep.host or '待确认'}；端口 {dep.port or '待确认'}；证据 `{dep.evidence_path}`")
            traces.append({"section": "部署手册-依赖", "path": dep.evidence_path})
        lines += ["", "## 启动顺序", "", "1. 准备已确认的依赖组件", "2. 核对连接信息", "3. 启动应用并做连通性验证", ""]
    elif doc_type == "操作手册":
        lines += ["## 角色操作", "", "- 产品经理：查看流程图、功能介绍和验收材料", "- 项目经理：查看工时、依赖和外部接口", "- 技术经理：核对模块、连接信息和方案路径", ""]
    elif doc_type == "功能介绍":
        lines += ["## 模块", ""]
        for mod in modules:
            lines.append(f"- {mod.name}（{mod.category}）：{mod.responsibility}")
            traces.append({"section": "功能介绍-模块", "module_id": mod.id, "path": mod.root_path})
        lines += ["", "## 外部接口", ""]
        for api in db.query(ExternalApi).filter(ExternalApi.snapshot_id.in_(_latest_snapshot_ids(db, project.id) or [-1])).all():
            lines.append(f"- {api.name} / {api.core_feature or api.method}：{api.url or '地址待确认'}；证据 `{api.evidence_path}`")
            traces.append({"section": "功能介绍-接口", "path": api.evidence_path})
    elif doc_type == "验收材料":
        if not requirement or not requirement.frozen:
            lines += ["需求尚未冻结，本稿为草稿。", ""]
        lines += ["## 验收条目", ""]
        items = db.query(RequirementItem).filter(RequirementItem.requirement_id == requirement.id).all() if requirement else []
        for item in items:
            lines.append(f"- [{item.code}] {item.title}：{item.acceptance}")
            traces.append({"section": f"验收-{item.code}", "item_id": item.id, "module_id": item.module_id})
    return "\n".join(lines), traces


def fill_template(template: str, values: dict) -> str:
    result = template
    for key, value in values.items():
        result = result.replace("{{" + key + "}}", str(value))
    # 未识别占位符保留为待补充
    import re
    result = re.sub(r"\{\{[^}]+\}\}", "待补充", result)
    return result


def save_doc(db: Session, project: Project, doc_type: str, requirement: Requirement | None, markdown: str, traces: list[dict], model_name: str) -> AcceptanceDoc:
    last = (
        db.query(AcceptanceDoc)
        .filter(AcceptanceDoc.project_id == project.id, AcceptanceDoc.doc_type == doc_type, AcceptanceDoc.requirement_id == (requirement.id if requirement else None))
        .order_by(AcceptanceDoc.version.desc())
        .first()
    )
    version = (last.version + 1) if last else 1
    status = "草稿"
    if requirement and requirement.frozen and doc_type == "验收材料":
        status = "已冻结"
    doc = AcceptanceDoc(
        project_id=project.id,
        requirement_id=requirement.id if requirement else None,
        doc_type=doc_type,
        title=f"{project.name}-{doc_type}",
        version=version,
        status=status,
        markdown=markdown,
        snapshot_id=requirement.snapshot_id if requirement else None,
        model_name=model_name,
    )
    db.add(doc)
    db.flush()
    for trace in traces:
        db.add(TraceLink(
            doc_id=doc.id,
            section_code=trace.get("section") or doc_type,
            requirement_item_id=trace.get("item_id"),
            module_id=trace.get("module_id"),
            file_path=trace.get("path") or "",
            snapshot_id=doc.snapshot_id,
        ))
    if doc_type == "验收材料" and requirement:
        for item in db.query(RequirementItem).filter(RequirementItem.requirement_id == requirement.id).all():
            db.add(ChecklistItem(doc_id=doc.id, requirement_item_id=item.id, module_id=item.module_id, text=item.acceptance or item.title))
    db.commit()
    return doc


def export_docx(doc: AcceptanceDoc) -> Path:
    out_dir = Path(settings.doc_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"doc-{doc.id}-v{doc.version}.docx"
    document = Document()
    for line in doc.markdown.splitlines():
        if line.startswith("# "):
            document.add_heading(line[2:], level=1)
        elif line.startswith("## "):
            document.add_heading(line[3:], level=2)
        else:
            document.add_paragraph(line)
    document.save(path)
    return path


def build_flow(db: Session, project: Project) -> list[FlowChart]:
    modules = [m for m in _modules(db, project.id) if m.category in {"核心", "重要"}][:6]
    if not modules:
        modules = _modules(db, project.id)[:4]
    db.query(FlowChart).filter(FlowChart.project_id == project.id).delete()
    charts = []
    nodes = [{"id": "start", "label": "业务触发", "kind": "start"}]
    edges = []
    prev = "start"
    for mod in modules:
        nid = f"m{mod.id}"
        nodes.append({"id": nid, "label": mod.name, "module_id": mod.id, "path": mod.root_path, "kind": "step"})
        edges.append({"from": prev, "to": nid, "label": "主路径"})
        prev = nid
    nodes.append({"id": "fail", "label": "失败或待确认", "kind": "exception"})
    nodes.append({"id": "end", "label": "结束", "kind": "end"})
    edges.append({"from": prev, "to": "end", "label": "完成"})
    edges.append({"from": prev, "to": "fail", "label": "异常"})
    edges.append({"from": "fail", "to": "end", "label": "退出"})
    walk = {
        "role": "业务办理人",
        "sample": "一条待处理业务",
        "main": [n["label"] for n in nodes if n["kind"] in {"start", "step", "end"}],
        "exception": ["业务触发", "失败或待确认", "结束"],
    }
    main = FlowChart(
        project_id=project.id,
        chart_type="主体",
        title=f"{project.name}主体业务流程图",
        graph_json=json.dumps({"nodes": nodes, "edges": edges, "closed": True}, ensure_ascii=False),
        walkthrough_json=json.dumps(walk, ensure_ascii=False),
    )
    db.add(main)
    charts.append(main)
    for mod in modules:
        cnodes = [
            {"id": "start", "label": "进入" + mod.name, "kind": "start", "module_id": mod.id, "path": mod.root_path},
            {"id": "do", "label": mod.responsibility[:40] or mod.name, "kind": "step", "module_id": mod.id},
            {"id": "fail", "label": "处理失败", "kind": "exception"},
            {"id": "end", "label": "结束", "kind": "end"},
        ]
        cedges = [
            {"from": "start", "to": "do", "label": "主路径"},
            {"from": "do", "to": "end", "label": "完成"},
            {"from": "do", "to": "fail", "label": "异常"},
            {"from": "fail", "to": "end", "label": "退出"},
        ]
        chart = FlowChart(
            project_id=project.id,
            chart_type="核心功能",
            title=f"{mod.name}核心功能流程图",
            graph_json=json.dumps({"nodes": cnodes, "edges": cedges, "closed": True}, ensure_ascii=False),
            walkthrough_json=json.dumps({
                "role": "经办人",
                "sample": mod.name,
                "main": [n["label"] for n in cnodes if n["kind"] != "exception"],
                "exception": ["进入" + mod.name, "处理失败", "结束"],
            }, ensure_ascii=False),
        )
        db.add(chart)
        charts.append(chart)
    db.commit()
    return charts
