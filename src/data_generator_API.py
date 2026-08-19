#!/usr/bin/env python3
"""
data_generator_API.py

API de linha de comando para geração de dados sintéticos e pseudoaleatórios
para uma cadeia de suprimentos, conforme especificado em context.txt.

Uso:
    python3 data_generator_API.py [config_file] [-clear] [-insert]

Argumentos:
    config_file   Caminho do arquivo de configuração a usar. Se omitido,
                  utiliza "config.txt" no mesmo diretório do script.
                  Ex: python3 data_generator_API.py config2.txt

    -clear        Antes de gerar os dados, remove o "index.txt" e o
                  diretório "GeneratedData/" de uma execução anterior.

    -insert       Ao final da geração, invoca automaticamente o script
                  "dataInsertDB.py" (mesmo diretório) para inserir os
                  dados gerados no banco de dados configurado em
                  "credenciais.txt".

Exemplos:
    python3 data_generator_API.py
    python3 data_generator_API.py config2.txt
    python3 data_generator_API.py config2.txt -clear -insert

Saídas geradas (no diretório do script):
    GeneratedData/*.csv   Uma tabela por ator, a tabela de produtos e uma
                          tabela por relação.
    index.txt             Manifesto "nome_tabela,id" — nome_tabela é
                          idêntico ao nome do arquivo CSV correspondente
                          (sem extensão), usado por dataInsertDB.py.

Determinismo: o gerador pseudoaleatório utilizado é o módulo `random` da
biblioteca padrão do Python (algoritmo Mersenne Twister), inicializado uma
única vez com a SEED fornecida na configuração. Todas as operações
aleatórias (embaralhamento de produtos e geração dos valores da
distribuição Normal) usam essa mesma instância global, garantindo que a
mesma SEED + a mesma config produzam sempre o mesmo resultado,
independente do sistema operacional.

Arredondamento: os valores de demanda são arredondados usando a função
`round()` nativa do Python (round-half-to-even / "banker's rounding"),
conforme permitido pela RTF5.5.
"""

import argparse
import os
import random
import shutil
import subprocess
import sys
import time
import csv

from kv_config_parser import parse_kv_file, require_keys, KVParseError

# Alias local: mantém o nome usado historicamente neste script para os
# erros de leitura/interpretação do arquivo de configuração.
ConfigError = KVParseError

DEFAULT_CONFIG_FILENAME = "config.txt"
OUTPUT_DIRNAME = "GeneratedData"
INDEX_FILENAME = "index.txt"

REQUIRED_KEYS = [
    "seed",
    "tables_names",
    "number_of_elements_in_an_table",
    "relations",
    "number_of_parameters_in_a_relation",
    "names_of_relation_table",
    "number_of_elements_an_realation",
    "standard_deviation_of_relation_value_generated",
    "average_of_relation_value_generated",
    "decimal_places",
]

RET1_ERROR_MSG = ("A soma dos number_of_elements_in_an_table tem valor diferente "
                   "da quantidade de products. Execução abortada.")


class BusinessRuleError(Exception):
    """Erro de violação de regra de negócio (RET1, NS4, etc)."""


# ----------------------------------------------------------------------
# CLI (argumentos de linha de comando)
# ----------------------------------------------------------------------
def parse_cli_args(argv=None):
    parser = argparse.ArgumentParser(
        prog="data_generator_API.py",
        description="Gerador de dados sintéticos e pseudoaleatórios para cadeia de suprimentos.",
    )
    parser.add_argument(
        "config_file",
        nargs="?",
        default=None,
        help=f"Arquivo de configuração a usar (padrão: {DEFAULT_CONFIG_FILENAME}).",
    )
    parser.add_argument(
        "-clear",
        dest="clear",
        action="store_true",
        help="Remove index.txt e GeneratedData/ de execuções anteriores antes de gerar.",
    )
    parser.add_argument(
        "-insert",
        dest="insert",
        action="store_true",
        help="Invoca dataInsertDB.py automaticamente ao final da geração.",
    )
    return parser.parse_args(argv)


def resolve_config_path(script_dir, config_file_arg):
    filename = config_file_arg or DEFAULT_CONFIG_FILENAME
    if os.path.isabs(filename) or os.path.dirname(filename):
        return filename, os.path.basename(filename)
    return os.path.join(script_dir, filename), filename


# ----------------------------------------------------------------------
# Validações estruturais (RTNF3) e de negócio (RET1 / RTF2)
# ----------------------------------------------------------------------
def validate_config(config):
    tables_names = config["tables_names"]
    n_elements = config["number_of_elements_in_an_table"]
    relations = config["relations"]
    n_params = config["number_of_parameters_in_a_relation"]
    rel_names = config["names_of_relation_table"]
    n_elements_rel = config["number_of_elements_an_realation"]
    std_devs = config["standard_deviation_of_relation_value_generated"]
    averages = config["average_of_relation_value_generated"]
    decimal_places = config["decimal_places"]

    if not isinstance(tables_names, list) or not isinstance(n_elements, list):
        raise ConfigError("'tables_names' e 'number_of_elements_in_an_table' devem ser listas.")
    if len(tables_names) != len(n_elements):
        raise ConfigError(
            "Inconsistência: 'tables_names' e 'number_of_elements_in_an_table' "
            "possuem tamanhos diferentes."
        )

    rel_lists = {
        "relations": relations,
        "number_of_parameters_in_a_relation": n_params,
        "names_of_relation_table": rel_names,
        "number_of_elements_an_realation": n_elements_rel,
        "standard_deviation_of_relation_value_generated": std_devs,
        "average_of_relation_value_generated": averages,
    }
    for name, val in rel_lists.items():
        if not isinstance(val, list):
            raise ConfigError(f"'{name}' deve ser uma lista.")
    lengths = {name: len(val) for name, val in rel_lists.items()}
    if len(set(lengths.values())) > 1:
        raise ConfigError(
            "Inconsistência entre listas de relações (tamanhos diferentes): "
            f"{lengths}"
        )

    if "products" not in tables_names:
        raise ConfigError("A tabela 'products' não foi encontrada em 'tables_names'.")

    if decimal_places is None:
        raise ConfigError("O campo 'decimal_places' é obrigatório.")
    if not isinstance(decimal_places, int) or isinstance(decimal_places, bool) or decimal_places < 0:
        raise ConfigError("O campo 'decimal_places' deve ser um número inteiro não negativo.")

    # RTF2 / RET1: soma das quantidades de produtos de cada relação deve
    # ser igual ao total de produtos.
    products_idx = tables_names.index("products")
    n_products = n_elements[products_idx]
    if sum(n_elements_rel) != n_products:
        raise BusinessRuleError(RET1_ERROR_MSG)

    for actor_table, product_table in relations:
        if product_table != "products":
            raise ConfigError(
                f"Relação inválida {(actor_table, product_table)}: apenas 'products' "
                "pode se relacionar com os demais elementos (NS2)."
            )
        if actor_table not in tables_names:
            raise ConfigError(
                f"Ator '{actor_table}' referenciado em 'relations' não existe em 'tables_names'."
            )

    return products_idx, n_products


# ----------------------------------------------------------------------
# Geração das tabelas de atores e produtos (RTF3 / RTF4)
# ----------------------------------------------------------------------
def build_actor_and_product_tables(config, products_idx, n_products):
    tables_names = config["tables_names"]
    n_elements = config["number_of_elements_in_an_table"]

    actor_ids_by_table = {}
    counter = 1
    for idx, name in enumerate(tables_names):
        if idx == products_idx:
            continue
        n = n_elements[idx]
        ids = list(range(counter, counter + n))
        actor_ids_by_table[name] = ids
        counter += n

    product_ids = list(range(1, n_products + 1))
    return actor_ids_by_table, product_ids


# ----------------------------------------------------------------------
# Geração das tabelas de relação (RTF5)
# ----------------------------------------------------------------------
def relation_row_count(actor_ids_by_table, relations, n_elements_rel):
    """Total de linhas de todas as relações: cada ator de uma tabela
    demanda TODOS os produtos do segmento sorteado para aquela relação
    (produto cartesiano ator x produto)."""
    total = 0
    for i, (actor_table, _) in enumerate(relations):
        total += len(actor_ids_by_table[actor_table]) * n_elements_rel[i]
    return total


def build_relation_tables(config, actor_ids_by_table, product_ids, progress):
    relations = config["relations"]
    rel_names = config["names_of_relation_table"]
    n_elements_rel = config["number_of_elements_an_realation"]
    std_devs = config["standard_deviation_of_relation_value_generated"]
    averages = config["average_of_relation_value_generated"]
    decimal_places = config["decimal_places"]

    # RTF5.2: embaralha a lista completa de produtos uma única vez e
    # particiona em segmentos contíguos, na ordem das relações.
    # 'number_of_elements_an_realation[i]' é a QUANTIDADE DE PRODUTOS
    # sorteados exclusivamente para a relação i (não o total de linhas
    # da tabela de relação resultante).
    shuffled_products = product_ids.copy()
    random.shuffle(shuffled_products)

    relation_rows = {}
    offset = 0
    for i, (actor_table, _) in enumerate(relations):
        size = n_elements_rel[i]
        segment = shuffled_products[offset: offset + size]
        offset += size

        actor_ids = actor_ids_by_table[actor_table]

        # RTF5.3 (revisado): TODOS os atores da tabela demandam TODOS os
        # produtos sorteados para essa relação — produto cartesiano.
        # Ex: 120 atores x 10 produtos sorteados = 1200 linhas de demanda.
        # Os 'size' produtos permanecem exclusivos desta relação (NS4).
        mean = averages[i]
        std = std_devs[i]
        rows = []
        for actor_id in actor_ids:
            for product_id in segment:
                # RTF5.4 / RTF5.5: valor ~ Normal(media, desvio),
                # truncado em zero e arredondado.
                value = random.gauss(mean, std)
                if value < 0:
                    value = 0
                value = round(value, decimal_places)
                rows.append((actor_id, product_id, value))
                progress.tick()

        relation_rows[rel_names[i]] = rows

    return relation_rows


# ----------------------------------------------------------------------
# Barra de progresso (RTF7)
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
# Persistência em CSV (RTF6)
# ----------------------------------------------------------------------
def write_id_table(output_dir, table_name, ids):
    path = os.path.join(output_dir, f"{table_name}.csv")
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["ID"])
        for _id in ids:
            writer.writerow([_id])


def write_relation_table(output_dir, table_name, rows):
    path = os.path.join(output_dir, f"{table_name}.csv")
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["ID_ATOR", "ID_PRODUTO", "VALOR_DEMANDA"])
        for actor_id, product_id, value in rows:
            writer.writerow([actor_id, product_id, value])


# ----------------------------------------------------------------------
# index.txt — manifesto tabela -> id único (usado por dataInsertDB.py)
# ----------------------------------------------------------------------
def write_index_file(index_path, entries):
    """Grava linhas 'nome_tabela,id'. 'nome_tabela' é idêntico ao nome
    do arquivo CSV gerado (sem extensão), criando um mapeamento direto
    entre uma linha do índice e um arquivo em GeneratedData/."""
    with open(index_path, "w", encoding="utf-8") as f:
        for table_name, table_id in entries:
            f.write(f"{table_name},{table_id}\n")


# ----------------------------------------------------------------------
# Flag -clear: limpeza de execução anterior
# ----------------------------------------------------------------------
def clear_previous_run(index_path, output_dir):
    removed = []
    if os.path.isfile(index_path):
        os.remove(index_path)
        removed.append(os.path.basename(index_path))
    if os.path.isdir(output_dir):
        shutil.rmtree(output_dir)
        removed.append(os.path.basename(output_dir) + os.sep)

    if removed:
        print(f"Flag -clear: removido(s) {', '.join(removed)}.")
    else:
        print("Flag -clear: nada para remover (primeira execução).")


# ----------------------------------------------------------------------
# Flag -insert: invoca dataInsertDB.py ao final da execução
# ----------------------------------------------------------------------
def run_insert_script(script_dir):
    insert_script = os.path.join(script_dir, "dataInsertDB.py")
    if not os.path.isfile(insert_script):
        print("ERRO: 'dataInsertDB.py' não encontrado; flag -insert ignorada.")
        return 1

    print("\nFlag -insert: invocando dataInsertDB.py ...\n")
    result = subprocess.run([sys.executable, insert_script], cwd=script_dir)
    if result.returncode != 0:
        print(f"AVISO: dataInsertDB.py terminou com código de saída {result.returncode}.")
    return result.returncode


# ----------------------------------------------------------------------
# Main
# ----------------------------------------------------------------------
def main():
    start_time = time.perf_counter()

    script_dir = os.path.dirname(os.path.abspath(__file__))
    args = parse_cli_args()
    config_path, config_display_name = resolve_config_path(script_dir, args.config_file)

    try:
        raw_config = parse_kv_file(config_path)
        config = require_keys(raw_config, REQUIRED_KEYS)
        products_idx, n_products = validate_config(config)
    except ConfigError:
        print(f"ERRO: Não foi possível ler/interpretar o arquivo {config_display_name}")
        sys.exit(1)
    except BusinessRuleError as exc:
        # Config foi lido/interpretado com sucesso, mas viola uma regra
        # de negócio (ex: RET1). Reporta o erro específico.
        print(f"SUCESSO: Arquivo {config_display_name} ok, inicializando processamento.")
        print(str(exc))
        sys.exit(1)

    print(f"SUCESSO: Arquivo {config_display_name} ok, inicializando processamento.")

    # RTNF1: inicializa o gerador pseudoaleatório global com a SEED.
    random.seed(config["seed"])

    output_dir = os.path.join(script_dir, OUTPUT_DIRNAME)
    index_path = os.path.join(script_dir, INDEX_FILENAME)

    if args.clear:
        clear_previous_run(index_path, output_dir)

    os.makedirs(output_dir, exist_ok=True)

    actor_ids_by_table, product_ids = build_actor_and_product_tables(
        config, products_idx, n_products
    )

    # Grava a tabela de produtos (RTF3)
    products_table_name = config["tables_names"][products_idx]
    write_id_table(output_dir, products_table_name, product_ids)

    # Grava as tabelas de atores (RTF4)
    for table_name, ids in actor_ids_by_table.items():
        write_id_table(output_dir, table_name, ids)

    total_relation_rows = relation_row_count(
        actor_ids_by_table, config["relations"], config["number_of_elements_an_realation"]
    )
    progress = ProgressBar(total_relation_rows)

    try:
        relation_rows = build_relation_tables(config, actor_ids_by_table, product_ids, progress)
    except BusinessRuleError as exc:
        print()
        print(str(exc))
        sys.exit(1)

    for table_name, rows in relation_rows.items():
        write_relation_table(output_dir, table_name, rows)

    progress.finish()

    # index.txt: uma linha por tabela gerada (produtos, atores e relações),
    # na forma "nome_tabela,id" — id inteiro único e sequencial.
    index_entries = []
    counter = 1
    index_entries.append((products_table_name, counter))
    counter += 1
    for table_name in actor_ids_by_table:
        index_entries.append((table_name, counter))
        counter += 1
    for table_name in relation_rows:
        index_entries.append((table_name, counter))
        counter += 1
    write_index_file(index_path, index_entries)

    elapsed = time.perf_counter() - start_time
    print("Geração bem sucedida.")
    print(f"Tempo de execução: {elapsed:.4f} segundos")

    if args.insert:
        insert_rc = run_insert_script(script_dir)
        if insert_rc != 0:
            sys.exit(insert_rc)


if __name__ == "__main__":
    main()