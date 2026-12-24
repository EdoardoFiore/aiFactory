"""Compact summaries of API descriptions: OpenAPI/Swagger, Postman, OData $metadata, WSDL, GraphQL SDL.

The summary is a list of operations ({method, path, summary, params, body, tags}) small enough to
page through with the api_spec tool, plus a title and the format.
"""
from __future__ import annotations

import json
import re
from typing import Any

import yaml

try:  # stdlib XML parsing of untrusted text: defusedxml blocks entity expansion attacks when present
    from defusedxml import ElementTree as ET  # type: ignore
except ImportError:  # pragma: no cover
    import xml.etree.ElementTree as ET  # noqa: N817

MAX_OPS = 5000


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _openapi(d: dict[str, Any]) -> dict[str, Any]:
    ops = []
    base = ""
    if d.get("swagger"):
        base = d.get("basePath", "") or ""
    for path, item in (d.get("paths") or {}).items():
        if not isinstance(item, dict):
            continue
        common = item.get("parameters") or []
        for m, op in item.items():
            if m.upper() not in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS") or not isinstance(op, dict):
                continue
            params = []
            for p in [*common, *(op.get("parameters") or [])]:
                if isinstance(p, dict) and p.get("name"):
                    params.append(f"{p['name']}:{p.get('in', '?')}{'*' if p.get('required') else ''}")
                elif isinstance(p, dict) and p.get("$ref"):
                    params.append(p["$ref"].rsplit("/", 1)[-1])
            ops.append({"method": m.upper(), "path": base + path,
                        "summary": (op.get("summary") or op.get("operationId") or op.get("description") or "")[:200],
                        "params": params[:20], "body": bool(op.get("requestBody")) or any(
                            isinstance(p, dict) and p.get("in") == "body" for p in op.get("parameters") or []),
                        "tags": op.get("tags", [])[:3]})
            if len(ops) >= MAX_OPS:
                break
    sec = list((d.get("components", {}) or {}).get("securitySchemes", {}).keys()) or \
        list((d.get("securityDefinitions") or {}).keys())
    servers = [s.get("url") for s in d.get("servers", []) if isinstance(s, dict)]
    return {"format": "openapi" if d.get("openapi") else "swagger", "title": (d.get("info") or {}).get("title", ""),
            "version": str((d.get("info") or {}).get("version", "")), "servers": servers[:5], "security": sec,
            "ops": ops}


def _postman(d: dict[str, Any]) -> dict[str, Any]:
    ops: list[dict[str, Any]] = []

    def walk(items: list, folder: str) -> None:
        for it in items:
            if len(ops) >= MAX_OPS:
                return
            if "item" in it:
                walk(it["item"], f"{folder}/{it.get('name', '')}".strip("/"))
                continue
            req = it.get("request") or {}
            url = req.get("url")
            if isinstance(url, dict):
                url = url.get("raw") or "/" + "/".join(url.get("path") or [])
            ops.append({"method": str(req.get("method", "GET")).upper(), "path": str(url or ""),
                        "summary": it.get("name", "")[:200], "params": [], "body": bool(req.get("body")),
                        "tags": [folder] if folder else []})

    walk(d.get("item") or [], "")
    return {"format": "postman", "title": (d.get("info") or {}).get("name", ""), "ops": ops}


def _odata(root: Any) -> dict[str, Any]:
    types: dict[str, dict[str, Any]] = {}
    ops = []
    for el in root.iter():
        tag = _strip_ns(el.tag)
        if tag == "EntityType":
            props = [f"{p.get('Name')}:{(p.get('Type') or '').replace('Edm.', '')}" for p in el
                     if _strip_ns(p.tag) == "Property"]
            navs = [p.get("Name") for p in el if _strip_ns(p.tag) == "NavigationProperty"]
            keys = [r.get("Name") for k in el if _strip_ns(k.tag) == "Key" for r in k]
            types[el.get("Name", "")] = {"props": props, "navs": navs, "keys": keys}
    for el in root.iter():
        tag = _strip_ns(el.tag)
        if tag == "EntitySet":
            t = (el.get("EntityType") or "").rsplit(".", 1)[-1]
            info = types.get(t, {})
            ops.append({"method": "GET", "path": f"/{el.get('Name')}", "summary":
                        f"entity set of {t}; key {','.join(info.get('keys', []))}; fields "
                        f"{', '.join(info.get('props', [])[:25])}"
                        + (f"; navigation {', '.join(info.get('navs', [])[:10])}" if info.get("navs") else ""),
                        "params": ["$filter", "$select", "$expand", "$top", "$skip", "$orderby"], "body": False,
                        "tags": ["entityset"]})
        elif tag in ("FunctionImport", "ActionImport", "Function", "Action") and el.get("Name"):
            ops.append({"method": "GET" if "Function" in tag else "POST", "path": f"/{el.get('Name')}",
                        "summary": tag, "params": [p.get("Name") for p in el if _strip_ns(p.tag) == "Parameter"][:15],
                        "body": "Action" in tag, "tags": [tag.lower()]})
        if len(ops) >= MAX_OPS:
            break
    return {"format": "odata", "title": "OData service", "ops": ops, "entity_types": len(types)}


def _wsdl(root: Any) -> dict[str, Any]:
    ops = []
    seen = set()
    for el in root.iter():
        if _strip_ns(el.tag) == "operation" and el.get("name") and el.get("name") not in seen:
            seen.add(el.get("name"))
            ops.append({"method": "POST", "path": f"SOAP {el.get('name')}", "summary": "SOAP operation",
                        "params": [], "body": True, "tags": ["soap"]})
    return {"format": "wsdl", "title": root.get("name") or "SOAP service", "ops": ops[:MAX_OPS]}


def _graphql_sdl(text: str) -> dict[str, Any]:
    ops = []
    for kind, body in re.findall(r"type\s+(Query|Mutation)\s*\{(.*?)\}", text, re.S):
        for name in re.findall(r"^\s*(\w+)\s*[(:]", body, re.M):
            ops.append({"method": "POST", "path": f"{kind.lower()} {name}", "summary": f"GraphQL {kind.lower()}",
                        "params": [], "body": True, "tags": [kind.lower()]})
    types = re.findall(r"^\s*type\s+(\w+)", text, re.M)
    return {"format": "graphql", "title": "GraphQL schema", "ops": ops, "types": types[:200]}


def parse(text: str) -> dict[str, Any]:
    s = text.lstrip()
    if s.startswith("<"):
        try:
            root = ET.fromstring(s.encode())
        except Exception as e:
            raise ValueError(f"invalid XML: {e}") from e
        tag = _strip_ns(root.tag)
        if tag == "Edmx" or any(_strip_ns(e.tag) == "EntityContainer" for e in root.iter()):
            return _odata(root)
        if tag == "definitions":
            return _wsdl(root)
        raise ValueError(f"unknown XML document <{tag}>")
    if re.search(r"^\s*(type|schema|input|enum)\s+\w+", s, re.M) and "{" in s and not s.startswith(("{", "[")):
        return _graphql_sdl(s)
    try:
        d = json.loads(s)
    except ValueError:
        try:
            d = yaml.safe_load(s)
        except yaml.YAMLError as e:
            raise ValueError(f"not JSON, YAML, XML or GraphQL SDL: {e}") from e
    if not isinstance(d, dict):
        raise ValueError("unsupported document")
    if d.get("openapi") or d.get("swagger"):
        return _openapi(d)
    if "item" in d and "info" in d:
        return _postman(d)
    if (d.get("data") or {}).get("__schema"):
        sch = d["data"]["__schema"]
        names = {t.get("name"): t for t in sch.get("types", [])}
        ops = []
        for kind in ("queryType", "mutationType"):
            tn = (sch.get(kind) or {}).get("name")
            for f in (names.get(tn) or {}).get("fields") or []:
                ops.append({"method": "POST", "path": f"{kind[:-4]} {f.get('name')}",
                            "summary": (f.get("description") or "")[:200], "params":
                            [a.get("name") for a in f.get("args") or []][:15], "body": True, "tags": [kind[:-4]]})
        return {"format": "graphql", "title": "GraphQL schema (introspection)", "ops": ops}
    raise ValueError("unrecognised API description (expected OpenAPI, Swagger, Postman, OData, WSDL or GraphQL)")


def page(summary: dict[str, Any], flt: str = "", offset: int = 0, limit: int = 60) -> str:
    ops = summary.get("ops", [])
    if flt:
        f = flt.lower()
        ops = [o for o in ops if f in o["path"].lower() or f in o.get("summary", "").lower()
               or any(f in str(t).lower() for t in o.get("tags", []))]
    chunk = ops[offset: offset + limit]
    lines = [f"{summary.get('format')} · {summary.get('title', '')} · {len(ops)} operations"
             + (f" matching '{flt}'" if flt else "")]
    if summary.get("servers"):
        lines.append("servers: " + ", ".join(summary["servers"]))
    if summary.get("security"):
        lines.append("security schemes: " + ", ".join(summary["security"]))
    for o in chunk:
        extra = f" params[{', '.join(o['params'])}]" if o.get("params") else ""
        lines.append(f"- {o['method']} {o['path']} — {o.get('summary', '')}{extra}{' (body)' if o.get('body') else ''}")
    if offset + limit < len(ops):
        lines.append(f"… {len(ops) - offset - limit} more: call again with offset={offset + limit}")
    return "\n".join(lines)
