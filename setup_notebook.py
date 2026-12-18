# Databricks notebook source
# /// script
# [tool.databricks.environment]
# environment_version = "6"
# ///
# MAGIC %md
# MAGIC # Databricks App / Lakebase 数量制限の確認
# MAGIC
# MAGIC SDKでワークスペース内の **Databricks Apps** と **Lakebase の Project・Branch** の現在数を列挙し、数量制限（Apps 3/ワークスペース、Project 3/ワークスペース、Branch 3/Project、ルートブランチ 3/Project）に対する使用状況を確認します。

# COMMAND ----------

# DBTITLE 1,SDKバージョン確認
# databricks-sdk のバージョン確認（PostgresAPI は 0.118.0 以降が必要）
# ※ DBR 同梱版（本環境では 0.122.0）で十分なので pip での更新はしない
import importlib.metadata as md_ver

sdk_version = md_ver.version("databricks-sdk")
print(f"databricks-sdk: {sdk_version}")
if tuple(int(x) for x in sdk_version.split(".")[:3]) < (0, 118, 0):
    print("⚠ 同梱版が 0.118.0 未満です。%pip install --upgrade 'databricks-sdk>=0.118.0' の後、restartPython が必要")
else:
    print("✔ 0.118.0 以降なので PostgresAPI (w.postgres.*) がそのまま使えます")

# COMMAND ----------

# DBTITLE 1,Databricks Apps の数を確認
# Databricks Apps の数を確認（ドキュメント上の制限: 3 アプリ/ワークスペース）
from databricks.sdk import WorkspaceClient

w = WorkspaceClient()

APPS_LIMIT = 3  

apps = sorted(a.name for a in w.apps.list())
print(f"Databricks Apps 数: {len(apps)} / {APPS_LIMIT} (ワークスペースあたり)")
print(f"残り: {APPS_LIMIT - len(apps)}")
for name in apps:
    print(f"  - {name}")

# COMMAND ----------

# DBTITLE 1,Lakebase Project の数を確認
# Lakebase Project の数を確認（ドキュメント上の制限: 3/ワークスペース）
PROJECTS_LIMIT = 3  

projects = list(w.postgres.list_projects(page_size=100))
print(f"Lakebase Project 数: {len(projects)} / {PROJECTS_LIMIT} (ワークスペースあたり)")
print(f"残り: {PROJECTS_LIMIT - len(projects)}")
for p in projects:
    display_name = p.spec.display_name if p.spec else None
    print(f"  - {p.name} (display_name={display_name})")

# COMMAND ----------

# DBTITLE 1,Projectごとのブランチ数（親+子）を確認
# Project ごとのブランチ列挙と 親+子 構造の確認
# ドキュメント上の制限: ブランチ 3/Project
BRANCHES_LIMIT = 3
#ROOT_BRANCHES_LIMIT = 3

for p in projects:
    branches = list(w.postgres.list_branches(parent=p.name))
    print(f"\n=== {p.name}: ブランチ合計 {len(branches)} / {BRANCHES_LIMIT} ===")
    root_count, child_count = 0, 0
    for b in branches:
        src = b.spec.source_branch if (b.spec and b.spec.source_branch) else None
        state = b.status.current_state if b.status else "?"
        protected = b.spec.is_protected if b.spec else None
        if src:
            child_count += 1
            kind = f"子 (source={src.split('/')[-1]})"
        else:
            root_count += 1
            kind = "ルート(親)"
        print(f"  - {b.name.split('/')[-1]}: state={state}, protected={protected}, {kind}")
    #print(f"  → ルート(親)ブランチ: {root_count} / {ROOT_BRANCHES_LIMIT}")
    #print(f"  → 子ブランチ: {child_count}  (親+子合計 {len(branches)})")

# COMMAND ----------

# MAGIC %md
# MAGIC ## Lakebase Project / Branchを作成
# MAGIC
# MAGIC 1. 最初に下のセルを Run all してウィジェットを表示（既定値では **何も作らない**）
# MAGIC 2. 上部ウィジェットで Project ID / Branch名を入力し、`3. 実行確認`を`作成を実行`へ変更
# MAGIC 3. 作成セルを再実行すると Project（`production` Branch＋primary compute 自動作成）とBranchが作られ、そのBranchに `stock_plan` テーブル＋初期データ8件も登録される
# MAGIC
# MAGIC * Project は **3個/ワークスペース** の枠を1つ消費します（Free Edition実証済み）
# MAGIC * Branchは同じProject内の production Branchからコピー作成する
# MAGIC * 削除は Lakebase UI から行う（BranchはTTL未満ならUIで削除可。Projectの削除は取り返しがつかないので注意）

# COMMAND ----------

# DBTITLE 1,作成パラメータ（ウィジェット）
# 作成対象の入力（上部ウィジェット）。既定の「確認のみ」では何も作らない
dbutils.widgets.text("new_project_id", "stock-management", "1. 作成するroject ID")
dbutils.widgets.text("new_branch_id", "my-branch", "2. 作成するBranch ID")
dbutils.widgets.dropdown("confirm_create", "確認のみ", ["確認のみ", "作成を実行"], "3. 実行確認")

# COMMAND ----------

# DBTITLE 1,Project 作成
# Project 作成（production Branch + primary compute が自動作成され、3個分の枠を1つ消費）
import re
from databricks.sdk import WorkspaceClient
from databricks.sdk.errors.platform import BadRequest
from databricks.sdk.service.postgres import Project, ProjectSpec

w = WorkspaceClient()
PROJECT_ID = dbutils.widgets.get("new_project_id").strip()
CONFIRM = dbutils.widgets.get("confirm_create")

if not re.fullmatch(r"[a-z][a-z0-9-]{0,62}", PROJECT_ID):
    raise ValueError(f"Project ID が不正: {PROJECT_ID!r}（先頭小文字英字、小文字英数字とハイフンのみ、63字以内）")

existing_projects = {p.name.removeprefix("projects/") for p in w.postgres.list_projects(page_size=100)}
print(f"既存 Project ({len(existing_projects)}/3): {sorted(existing_projects)}")

if CONFIRM != "作成を実行":
    print(f"[確認のみ] projects/{PROJECT_ID} は作成しません")
elif PROJECT_ID in existing_projects:
    print(f"[skip] projects/{PROJECT_ID} は既に存在します")
else:
    try:
        op = w.postgres.create_project(
            project_id=PROJECT_ID,
            project=Project(spec=ProjectSpec(
                display_name=PROJECT_ID,
                pg_version=18,
            )),
        )
        created = op.wait()  # 作成完了まで待機（通常数秒〜数十秒）
        print(f"[作成成功] {created.name}（production Branchと primary compute が自動作成されます）")
    except BadRequest as e:
        # 数量制限超過なら「workspace projects limit exceeded ... limit:"3"」がここに出る
        print(f"[作成失敗] {e}")

# COMMAND ----------

# DBTITLE 1,Branch作成
# Branch作成（production からコピー作成。Branchには有効期限が必要なので no_expiry=True）
import re
from databricks.sdk.errors.platform import BadRequest
from databricks.sdk.service.postgres import Branch, BranchSpec

# Branchは「1. Project ID」と同じProject内に作る
BRANCH_PROJECT = dbutils.widgets.get("new_project_id").strip().removeprefix("projects/")
BRANCH_PARENT = f"projects/{BRANCH_PROJECT}"
BRANCH_ID = dbutils.widgets.get("new_branch_id").strip()
CONFIRM = dbutils.widgets.get("confirm_create")

if not re.fullmatch(r"[a-z][a-z0-9-]{0,62}", BRANCH_ID):
    raise ValueError(f"Branch ID が不正: {BRANCH_ID!r}")

existing_branches = {b.name.rsplit("/", 1)[-1] for b in w.postgres.list_branches(parent=BRANCH_PARENT)}
print(f"{BRANCH_PARENT} の既存Branch ({len(existing_branches)}): {sorted(existing_branches)}")

if CONFIRM != "作成を実行":
    print(f"[確認のみ] {BRANCH_PARENT}/branches/{BRANCH_ID} は作成しません")
elif BRANCH_ID in existing_branches:
    print(f"[skip] {BRANCH_PARENT}/branches/{BRANCH_ID} は既に存在します")
else:
    try:
        op = w.postgres.create_branch(
            parent=BRANCH_PARENT,
            branch_id=BRANCH_ID,
            branch=Branch(spec=BranchSpec(
                source_branch=f"{BRANCH_PARENT}/branches/production",  # 親は常に production
                no_expiry=True,  # 無期限。TTLを付けたい場合は ttl=Duration(seconds=...) を指定
            )),
        )
        created = op.wait()
        print(f"[作成成功] {created.name}")
    except BadRequest as e:
        # 制限超過（Branch数や unarchived 上限など）なら理由がここに出る
        print(f"[作成失敗] {e}")

# COMMAND ----------

# MAGIC %md
# MAGIC ## 作成したBranchに stock_plan テーブルを作成
# MAGIC
# MAGIC Project / Branch作成と同じウィジェット（`1. Project ID`、`2. Branch ID`、`3. 実行確認`）を使い、**そのBranchのエンドポイントに接続して** `public.stock_plan` テーブルを作成し、初期データ8件を登録します。稼働中の production には触れません。

# COMMAND ----------

# ※ psycopg が無ければ自動インストール。「3. 実行確認」= 作成を実行 のときだけ実行
import subprocess, sys

try:
    import psycopg
except ModuleNotFoundError:
    subprocess.check_call([sys.executable, "-m", "pip", "install", "psycopg[binary]>=3.1.0"])
    import psycopg

import pandas as pd

# COMMAND ----------

# DBTITLE 1,stock_plan テーブル作成
# 作成したBranchに stock_plan テーブル作成 → 初期データ登録 → 確認SELECT
PROJECT_ID = dbutils.widgets.get("new_project_id").strip().removeprefix("projects/")
BRANCH_ID = dbutils.widgets.get("new_branch_id").strip()
CONFIRM = dbutils.widgets.get("confirm_create")
BRANCH_NAME = f"projects/{PROJECT_ID}/branches/{BRANCH_ID}"

branch_exists = any(b.name == BRANCH_NAME for b in w.postgres.list_branches(parent=f"projects/{PROJECT_ID}"))

if CONFIRM != "作成を実行":
    print(f"[確認のみ] {BRANCH_NAME} へのテーブル作成は行いません")
elif not branch_exists:
    print(f"[skip] {BRANCH_NAME} がありません。先に「Branch作成」セルを実行してください")
else:
    endpoints = list(w.postgres.list_endpoints(parent=BRANCH_NAME))
    if not endpoints:
        raise RuntimeError(f"{BRANCH_NAME} にエンドポイントがありません（Lakebase UIで作成してください）")

    endpoint = endpoints[0]
    HOST = endpoint.status.hosts.host
    USERNAME = w.current_user.me().user_name
    token = w.postgres.generate_database_credential(endpoint=endpoint.name).token

    with psycopg.connect(host=HOST, dbname="databricks_postgres", user=USERNAME,
                         password=token, sslmode="require", connect_timeout=15) as conn:
        cur = conn.cursor()

        # 1. テーブル作成（lakebase_table.sql と同じ定義）
        cur.execute("""
            CREATE TABLE IF NOT EXISTS public.stock_plan (
                product_code     TEXT PRIMARY KEY,
                product_name     TEXT NOT NULL,
                required_qty     INTEGER NOT NULL DEFAULT 0 CHECK (required_qty >= 0),
                store_stock      INTEGER NOT NULL DEFAULT 0 CHECK (store_stock >= 0),
                shortage_qty     INTEGER NOT NULL DEFAULT 0 CHECK (shortage_qty >= 0),
                warehouse_stock  INTEGER NOT NULL DEFAULT 0 CHECK (warehouse_stock >= 0),
                ship_request_qty INTEGER NOT NULL DEFAULT 0 CHECK (ship_request_qty >= 0),
                maker_order_qty  INTEGER NOT NULL DEFAULT 0 CHECK (maker_order_qty >= 0),
                updated_at       TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)

        # 2. 初期データ登録（既にあれば更新）
        cur.execute("""
            INSERT INTO public.stock_plan (
                product_code, product_name, required_qty, store_stock, shortage_qty,
                warehouse_stock, ship_request_qty, maker_order_qty
            ) VALUES
                ('TSHIRT',     '半袖Tシャツ',  198,  60, 138,  500, 138,  0),
                ('SWEAT',      'トレーナー',   191, 100,  91,   50,  50, 41),
                ('PARKA',      'パーカー',     226,  90, 136,  600, 136,  0),
                ('JACKET',     'ジャケット',   226,  20, 206,  300, 206,  0),
                ('SOCKS',      '靴下 3足組',    38, 150,   0,  400,   0,  0),
                ('INNER',      '長袖インナー', 415, 250, 165, 1200, 165,  0),
                ('CAP',        'キャップ',      21,  40,   0,   80,   0,  0),
                ('GLOVES',     '手袋',         124,  15, 109,   30,  30, 79)
            ON CONFLICT (product_code) DO UPDATE SET
                product_name     = EXCLUDED.product_name,
                required_qty     = EXCLUDED.required_qty,
                store_stock      = EXCLUDED.store_stock,
                shortage_qty     = EXCLUDED.shortage_qty,
                warehouse_stock  = EXCLUDED.warehouse_stock,
                ship_request_qty = EXCLUDED.ship_request_qty,
                maker_order_qty  = EXCLUDED.maker_order_qty,
                updated_at       = NOW()
        """)
        conn.commit()
        print(f"[成功] {BRANCH_NAME} に stock_plan を作成・登録しました（8件）")

        # 3. 確認SELECT
        cur.execute("""
            SELECT product_code     AS "商品コード",
                   product_name     AS "商品名",
                   required_qty     AS "需要予測",
                   store_stock      AS "店頭在庫",
                   shortage_qty     AS "不足数",
                   warehouse_stock  AS "倉庫在庫",
                   ship_request_qty AS "出庫依頼数",
                   maker_order_qty  AS "メーカー発注",
                   updated_at       AS "更新日時"
            FROM public.stock_plan
            ORDER BY product_code
        """)
        display(pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description]))
