#!/usr/bin/env python3
"""
dataInsertDB.py

Script complementar a data_generator_API.py. Lê o manifesto "index.txt"
(gerado por data_generator_API.py) e as credenciais de acesso a banco de
dados em "credenciais.txt", conecta-se ao banco configurado, garante que
cada tabela listada no índice exista (criando-a quando necessário) e
insere nela o conteúdo do respectivo arquivo CSV em "GeneratedData/".

Uso:
    python3 dataInsertDB.py [credenciais_file] [index_file]

Argumentos (ambos opcionais e posicionais):
    credenciais_file   Caminho do arquivo de credenciais. Padrão:
                        "credenciais.txt" no mesmo diretório do script.
    index_file          Caminho do manifesto de índice. Padrão:
                        "index.txt" no mesmo diretório do script.

Exemplos:
    python3 dataInsertDB.py
    python3 dataInsertDB.py credenciais2.txt
    python3 dataInsertDB.py credenciais.txt index.txt

Este script é normalmente invocado automaticamente por
data_generator_API.py quando a flag "-insert" é passada, mas também pode
ser executado isoladamente (por exemplo, para reinserir um GeneratedData/
já existente sem regerar os dados).

Formato de "index.txt" (gerado por data_generator_API.py):
    nome_tabela,id
onde "nome_tabela" é idêntico ao nome do arquivo CSV correspondente (sem
a extensão .csv) dentro de "GeneratedData/", criando um mapeamento direto
entre cada linha do índice e um arquivo CSV a inserir.

Formato de "credenciais.txt" (mesmo parser chave:valor de config.txt, ver
kv_config_parser.py):
    db_type  : "sqlite" | "mysql" | "postgres"
    database : nome do banco (mysql/postgres) ou caminho do arquivo .db
               (sqlite)
    host     : host do servidor (obrigatório para mysql/postgres)
    port     : porta do servidor (obrigatório para mysql/postgres)
    user     : usuário de acesso (obrigatório para mysql/postgres)
    password : senha de acesso (obrigatório para mysql/postgres)
Um exemplo comentado está disponível em "credenciais_test.txt".

Esquema das tabelas: inferido a partir do cabeçalho do CSV (idêntico às
colunas definidas em DEF5 de context.txt):
    ["ID"]                                  -> tabelas de ator/produtos
    ["ID_ATOR","ID_PRODUTO","VALOR_DEMANDA"] -> tabelas de relação
Qualquer outro cabeçalho é criado com colunas de texto (fallback), para
não impedir a execução em CSVs fora do padrão esperado.

Determinismo/paridade com data_generator_API.py: este script não realiza
nenhuma operação aleatória; ele apenas replica, no banco de dados, os
dados já determinísticos gerados anteriormente.
"""

import argparse
import csv
import os
import sys
import time

from kv_config_parser import parse_kv_file, require_keys, KVParseError

DEFAULT_CREDENTIALS_FILENAME = "credenciais.txt"
DEFAULT_INDEX_FILENAME = "index.txt"
DATA_DIRNAME = "GeneratedData"

# Colunas conhecidas (DEF5 de context.txt) e seus tipos SQL por backend.
# Chave: tupla de colunas do CSV (na ordem do cabeçalho).
# Valor: lista de definições "NOME TIPO" na mesma ordem, por db_type.
KNOWN_SCHEMAS = {
    ("ID",): {
        "sqlite": ["ID INTEGER PRIMARY KEY"],
        "mysql": ["ID INT PRIMARY KEY"],
        "postgres": ["ID INTEGER PRIMARY KEY"],
    },
    ("ID_ATOR", "ID_PRODUTO", "VALOR_DEMANDA"): {
        "sqlite": ["ID_ATOR INTEGER", "ID_PRODUTO INTEGER", "VALOR_DEMANDA REAL"],
        "mysql": ["ID_ATOR INT", "ID_PRODUTO INT", "VALOR_DEMANDA DOUBLE"],
        "postgres": ["ID_ATOR INTEGER", "ID_PRODUTO INTEGER", "VALOR_DEMANDA DOUBLE PRECISION"],
    },
}
FALLBACK_COLUMN_TYPE = {"sqlite": "TEXT", "mysql": "TEXT", "postgres": "TEXT"}

SUPPORTED_DB_TYPES = ("sqlite", "mysql", "postgres")


class InsertError(Exception):
    """Erro de configuração, conexão ou inserção no banco de dados."""


# ----------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------
def parse_cli_args(argv=None):
    parser = argparse.ArgumentParser(
        prog="dataInsertDB.py",
        description="Insere em banco de dados os dados gerados por data_generator_API.py.",
    )
    parser.add_argument(
        "credentials_file",
        nargs="?",
        default=None,
        help=f"Arquivo de credenciais a usar (padrão: {DEFAULT_CREDENTIALS_FILENAME}).",
    )
    parser.add_argument(
        "index_file",
        nargs="?",
        default=None,
        help=f"Arquivo de índice a usar (padrão: {DEFAULT_INDEX_FILENAME}).",
    )
    return parser.parse_args(argv)


def resolve_path(script_dir, arg_value, default_filename):
    filename = arg_value or default_filename
    if os.path.isabs(filename) or os.path.dirname(filename):
        return filename, os.path.basename(filename)
    return os.path.join(script_dir, filename), filename


# ----------------------------------------------------------------------
# Leitura de credenciais e do índice
# ----------------------------------------------------------------------
def load_credentials(path):
    raw = parse_kv_file(path)
    require_keys(raw, ["db_type", "database"])

    db_type = raw["db_type"]
    if not isinstance(db_type, str) or db_type.lower() not in SUPPORTED_DB_TYPES:
        raise KVParseError(
            f"'db_type' deve ser um dos valores {SUPPORTED_DB_TYPES}, recebido: {db_type!r}"
        )
    raw["db_type"] = db_type.lower()

    if raw["db_type"] in ("mysql", "postgres"):
        require_keys(raw, ["host", "port", "user", "password"])

    return raw


def load_index_file(path):
    """Lê 'index.txt' no formato 'nome_tabela,id' (uma linha por tabela
    gerada). Retorna a lista de nomes de tabela, na ordem do arquivo,
    ignorando linhas em branco."""
    if not os.path.isfile(path):
        raise InsertError(f"Arquivo de índice não encontrado: {path}")

    table_names = []
    with open(path, "r", encoding="utf-8") as f:
        for line_number, line in enumerate(f, start=1):
            line = line.strip()
            if not line:
                continue
            parts = line.split(",")
            if len(parts) != 2:
                raise InsertError(
                    f"Linha {line_number} de '{os.path.basename(path)}' fora do formato "
                    f"'nome_tabela,id': {line!r}"
                )
            table_name, table_id = parts[0].strip(), parts[1].strip()
            if not table_name or not table_id.isdigit():
                raise InsertError(
                    f"Linha {line_number} de '{os.path.basename(path)}' inválida: {line!r}"
                )
            table_names.append(table_name)

    if not table_names:
        raise InsertError(f"'{os.path.basename(path)}' não contém nenhuma tabela.")
    return table_names


# ----------------------------------------------------------------------
# Conexão com o banco de dados (sqlite3 / mysql / postgres)
# ----------------------------------------------------------------------
def connect(creds):
    db_type = creds["db_type"]

    if db_type == "sqlite":
        import sqlite3

        db_path = creds["database"]
        if not os.path.isabs(db_path):
            db_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), db_path)
        conn = sqlite3.connect(db_path)
        return conn

    if db_type == "mysql":
        try:
            import pymysql
        except ImportError as exc:
            raise InsertError(
                "db_type='mysql' requer a biblioteca 'pymysql' "
                "(instale com: python3 -m pip install pymysql)."
            ) from exc
        return pymysql.connect(
            host=creds["host"],
            port=int(creds["port"]),
            user=creds["user"],
            password=creds["password"],
            database=creds["database"],
        )

    if db_type == "postgres":
        try:
            import psycopg2
        except ImportError as exc:
            raise InsertError(
                "db_type='postgres' requer a biblioteca 'psycopg2' "
                "(instale com: python3 -m pip install psycopg2-binary)."
            ) from exc
        return psycopg2.connect(
            host=creds["host"],
            port=int(creds["port"]),
            user=creds["user"],
            password=creds["password"],
            dbname=creds["database"],
        )

    raise InsertError(f"db_type não suportado: {db_type}")


def placeholder(db_type):
    """Marcador de parâmetro na sintaxe SQL de cada backend."""
    return "?" if db_type == "sqlite" else "%s"


# ----------------------------------------------------------------------
# Existência e criação de tabelas
# ----------------------------------------------------------------------
def table_exists(cursor, db_type, table_name):
    if db_type == "sqlite":
        cursor.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name=?",
            (table_name,),
        )
    elif db_type == "mysql":
        cursor.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = DATABASE() AND table_name = %s",
            (table_name,),
        )
    else:  # postgres
        cursor.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_name = %s",
            (table_name.lower(),),
        )
    return cursor.fetchone() is not None


def column_definitions(db_type, header):
    """Resolve as definições de coluna para o CREATE TABLE a partir do
    cabeçalho do CSV (DEF4/DEF5 de context.txt). Cabeçalhos não
    reconhecidos caem no fallback (todas as colunas como TEXT)."""
    key = tuple(header)
    if key in KNOWN_SCHEMAS:
        return KNOWN_SCHEMAS[key][db_type]
    fallback_type = FALLBACK_COLUMN_TYPE[db_type]
    return [f"{col} {fallback_type}" for col in header]


def create_table(cursor, db_type, table_name, header):
    columns_sql = ", ".join(column_definitions(db_type, header))
    cursor.execute(f"CREATE TABLE {table_name} ({columns_sql})")


def ensure_table(conn, cursor, db_type, table_name, header):
    if table_exists(cursor, db_type, table_name):
        return False
    create_table(cursor, db_type, table_name, header)
    conn.commit()
    return True


# ----------------------------------------------------------------------
# Leitura do CSV e inserção
# ----------------------------------------------------------------------
def read_csv_table(csv_path):
    if not os.path.isfile(csv_path):
        raise InsertError(f"Arquivo CSV não encontrado: {csv_path}")
    with open(csv_path, "r", newline="", encoding="utf-8") as f:
        reader = csv.reader(f)
        header = next(reader, None)
        if header is None:
            raise InsertError(f"CSV vazio (sem cabeçalho): {csv_path}")
        rows = [tuple(row) for row in reader]
    return header, rows


def insert_rows(conn, cursor, db_type, table_name, header, rows):
    if not rows:
        return 0
    ph = placeholder(db_type)
    columns_sql = ", ".join(header)
    placeholders_sql = ", ".join([ph] * len(header))
    sql = f"INSERT INTO {table_name} ({columns_sql}) VALUES ({placeholders_sql})"
    cursor.executemany(sql, rows)
    conn.commit()
    return len(rows)


# ----------------------------------------------------------------------
# Barra de progresso (mesmo padrão de data_generator_API.py, RTF7)
# ----------------------------------------------------------------------
class ProgressBar:
    def __init__(self, total):
        self.total = max(total, 1)
        self.done = 0
        self.last_pct_shown = -1
        self._render()

    def tick(self, n=1):
        self.done += n
        pct = int((self.done / self.total) * 100)
        if pct != self.last_pct_shown and pct % 5 == 0:
            self.last_pct_shown = pct
            self._render()

    def _render(self):
        pct = int((self.done / self.total) * 100)
        bar_len = 30
        filled = int(bar_len * pct / 100)
        bar = "#" * filled + "-" * (bar_len - filled)
        sys.stdout.write(f"\r[{bar}] {pct:3d}%")
        sys.stdout.flush()

    def finish(self):
        self.done = self.total
        self.last_pct_shown = -1
        self._render()
        sys.stdout.write("\n")
        sys.stdout.flush()


# ----------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------
def main():
    start_time = time.perf_counter()

    script_dir = os.path.dirname(os.path.abspath(__file__))
    args = parse_cli_args()
    creds_path, creds_display_name = resolve_path(
        script_dir, args.credentials_file, DEFAULT_CREDENTIALS_FILENAME
    )
    index_path, index_display_name = resolve_path(
        script_dir, args.index_file, DEFAULT_INDEX_FILENAME
    )
    data_dir = os.path.join(script_dir, DATA_DIRNAME)

    try:
        creds = load_credentials(creds_path)
    except KVParseError:
        print(f"ERRO: Não foi possível ler/interpretar o arquivo {creds_display_name}")
        sys.exit(1)

    try:
        table_names = load_index_file(index_path)
    except InsertError as exc:
        print(f"ERRO: {exc}")
        sys.exit(1)

    if not os.path.isdir(data_dir):
        print(f"ERRO: Diretório '{DATA_DIRNAME}' não encontrado em {script_dir}")
        sys.exit(1)

    print(f"SUCESSO: Arquivo {creds_display_name} ok, conectando ao banco de dados "
          f"({creds['db_type']}).")

    try:
        conn = connect(creds)
    except InsertError as exc:
        print(f"ERRO: {exc}")
        sys.exit(1)
    except Exception as exc:  # erros de conexão específicos do driver
        print(f"ERRO: Falha ao conectar ao banco de dados: {exc}")
        sys.exit(1)

    cursor = conn.cursor()
    db_type = creds["db_type"]

    # Pré-carrega cabeçalho e linhas de cada CSV referenciado no índice,
    # para poder calcular o total de linhas e dirigir a barra de progresso.
    tables_data = []
    try:
        for table_name in table_names:
            csv_path = os.path.join(data_dir, f"{table_name}.csv")
            header, rows = read_csv_table(csv_path)
            tables_data.append((table_name, header, rows))
    except InsertError as exc:
        print(f"ERRO: {exc}")
        cursor.close()
        conn.close()
        sys.exit(1)

    total_rows = sum(len(rows) for _, _, rows in tables_data)
    progress = ProgressBar(total_rows)

    tables_created = 0
    rows_inserted = 0
    try:
        for table_name, header, rows in tables_data:
            created = ensure_table(conn, cursor, db_type, table_name, header)
            if created:
                tables_created += 1
            rows_inserted += insert_rows(conn, cursor, db_type, table_name, header, rows)
            progress.tick(len(rows))
    except Exception as exc:
        conn.rollback()
        progress.finish()
        print(f"ERRO: Falha ao inserir dados no banco: {exc}")
        cursor.close()
        conn.close()
        sys.exit(1)

    progress.finish()
    cursor.close()
    conn.close()

    elapsed = time.perf_counter() - start_time
    print("Inserção bem sucedida.")
    print(f"Tabelas criadas: {tables_created} | Tabelas processadas: {len(tables_data)} | "
          f"Linhas inseridas: {rows_inserted}")
    print(f"Tempo de execução: {elapsed:.4f} segundos")


if __name__ == "__main__":
    main()