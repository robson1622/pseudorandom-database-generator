#!/usr/bin/env python3
"""
kv_config_parser.py

Utilitário compartilhado para leitura de arquivos de configuração no
formato "chave : valor" usado tanto por data_generator_API.py
(config.txt / config2.txt) quanto por dataInsertDB.py (credenciais.txt).

Formato suportado:
    ======= SEÇÃO =======          -> ignorado (apenas organizacional)
    chave : valor                  -> valor interpretado via ast.literal_eval
    /* comentário */                -> removido antes do parsing
"""

import ast
import os
import re


class KVParseError(Exception):
    """Erro de leitura ou interpretação de um arquivo chave:valor."""


def parse_kv_file(path):
    """Lê e interpreta um arquivo no formato chave:valor.

    Retorna um dict {chave: valor_python}. Lança KVParseError em caso de
    arquivo inexistente ou valor que não possa ser interpretado.
    """
    if not os.path.isfile(path):
        raise KVParseError(f"Arquivo não encontrado: {path}")

    with open(path, "r", encoding="utf-8") as f:
        raw = f.read()

    # Remove comentários estilo C: /* ... */
    raw = re.sub(r"/\*.*?\*/", "", raw, flags=re.DOTALL)

    result = {}
    for line in raw.splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("="):
            continue  # cabeçalho de seção, ex: ======= SEED =======
        if ":" not in line:
            continue
        key, value_str = line.split(":", 1)
        key = key.strip()
        value_str = value_str.strip()

        if value_str == "":
            result[key] = None
            continue

        try:
            value = ast.literal_eval(value_str)
        except (ValueError, SyntaxError) as exc:
            raise KVParseError(f"Não foi possível interpretar o valor de '{key}': {exc}")

        result[key] = value

    return result


def require_keys(data, required_keys):
    """Garante que todas as chaves obrigatórias estejam presentes."""
    for key in required_keys:
        if key not in data:
            raise KVParseError(f"Campo obrigatório ausente: '{key}'")
    return data