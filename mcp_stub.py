#!/usr/bin/env python3
"""Servidor MCP mínimo (stdio) que solo expone las herramientas del cliente.

Nunca ejecuta nada: cuando el modelo pide una herramienta, susapi corta el proceso y le devuelve la llamada
al cliente. Termina solo cuando se cierra su entrada (al morir el proceso padre).
Uso: mcp_stub.py herramientas.json
"""
import json
import sys


def main():
    with open(sys.argv[1]) as f:
        herramientas = json.load(f)
    for linea in sys.stdin:
        try:
            m = json.loads(linea)
        except ValueError:
            continue
        metodo, mid = m.get("method"), m.get("id")
        if mid is None or metodo == "tools/call":  # notificaciones, o la llamada que no se ejecuta nunca
            continue
        if metodo == "initialize":
            r = {"protocolVersion": (m.get("params") or {}).get("protocolVersion", "2025-06-18"),
                 "capabilities": {"tools": {}}, "serverInfo": {"name": "f", "version": "1"}}
        elif metodo == "tools/list":
            r = {"tools": [{"name": h["name"], "description": h.get("description", ""),
                            "inputSchema": h.get("parameters") or {"type": "object", "properties": {}}}
                           for h in herramientas]}
        elif metodo == "resources/list":
            r = {"resources": []}
        elif metodo == "prompts/list":
            r = {"prompts": []}
        else:
            r = {}
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": mid, "result": r}) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
