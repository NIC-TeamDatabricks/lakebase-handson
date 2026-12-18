"""店舗在庫・出庫依頼管理アプリ (Databricks Apps + Lakebase Postgres 版)"""

import os

from databricks.sdk import WorkspaceClient
import pandas as pd
import psycopg
from psycopg_pool import ConnectionPool
import streamlit as st

st.set_page_config(page_title="1月の店舗在庫管理", page_icon="📦", layout="wide")

# 画面の列名 ⇔ テーブルの列名
COLUMNS = {
    "商品コード": "product_code",
    "商品名": "product_name",
    "需要予測": "required_qty",
    "店頭在庫": "store_stock",
    "不足数": "shortage_qty",
    "倉庫在庫": "warehouse_stock",
    "出庫依頼数": "ship_request_qty",
    "メーカー発注": "maker_order_qty",
}
QTY_COLS = ["需要予測", "店頭在庫", "不足数", "倉庫在庫", "出庫依頼数", "メーカー発注"]
# 自動計算する列(不足数のみ)。出庫依頼数・メーカー発注は常に手入力
AUTO_CALC_COLS = ["不足数"]
# 手で入力する列(編集可能にするのはこの2列だけ) — 列名にマークを付けて区別する
HAND_INPUT_COLS = ["出庫依頼数", "メーカー発注"]
# 不足数 > 0 のセルだけに適用する強調スタイル(該当セルの色付けに使用)
# 閲覧者のテーマ(ライト/ダーク)に合わせて見やすい色を使い分ける
if st.context.theme["type"] == "dark":
    SHORTAGE_STYLE = "background-color: #3B252A;color: #FF7070;font-weight: 600;"  # ダークモード用
else:
    SHORTAGE_STYLE = "background-color: #FDECEC;color: #B42318;font-weight: 600;"  # ライトモード用
# 編集を禁止する列(手入力2列以外のすべて)
LOCKED_COLS = [c for c in COLUMNS if c not in HAND_INPUT_COLS]
HAND_INPUT_MARK = "✍️"
HAND_INPUT_WIDTH = 110  # マーク+列名が収まる幅(他列は COL_WIDTH)
# 表の全列の幅を統一(px) — 8列で画面に収まるサイズに調整済み
COL_WIDTH = 60


# ---------------------------------------------------------------------------
# Lakebase 接続設定 (OAuth トークン自動ローテーション)
# ---------------------------------------------------------------------------
class OAuthConnection(psycopg.Connection):
    @classmethod
    def connect(cls, conninfo="", **kwargs):
        w = WorkspaceClient()
        endpoint_name = os.environ["ENDPOINT_NAME"]
        credential = w.postgres.generate_database_credential(endpoint=endpoint_name)
        kwargs["password"] = credential.token
        return super().connect(conninfo, **kwargs)


@st.cache_resource
def get_pool() -> ConnectionPool:
    username = os.environ["PGUSER"]
    host = os.environ["PGHOST"]
    port = os.environ.get("PGPORT", "5432")
    database = os.environ["PGDATABASE"]
    sslmode = os.environ.get("PGSSLMODE", "require")

    return ConnectionPool(
        conninfo=f"dbname={database} user={username} host={host} port={port} sslmode={sslmode}",
        connection_class=OAuthConnection,
        min_size=1,
        max_size=5,
        open=True,
    )


# ---------------------------------------------------------------------------
# Lakebase 読み書き処理
# ---------------------------------------------------------------------------
def load_from_db(pool: ConnectionPool) -> pd.DataFrame:
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(f"""
                SELECT {", ".join(COLUMNS.values())}
                FROM stock_plan
                ORDER BY product_code
            """)
            rows = cur.fetchall()
    return pd.DataFrame(rows, columns=list(COLUMNS.keys()))


def save_to_db(pool: ConnectionPool, df: pd.DataFrame):
    db_cols = list(COLUMNS.values())
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in db_cols[1:])
    records = [
        (str(r["商品コード"]).strip(), str(r["商品名"]).strip(), *(int(r[c]) for c in QTY_COLS))
        for _, r in df.iterrows()
    ]
    codes = [rec[0] for rec in records]

    with pool.connection() as conn:
        with conn.cursor() as cur:
            # 画面で削除された行をテーブルからも削除
            cur.execute("DELETE FROM stock_plan WHERE NOT (product_code = ANY(%s))", (codes,))
            cur.executemany(
                f"""
                INSERT INTO stock_plan ({", ".join(db_cols)})
                VALUES ({", ".join(["%s"] * len(db_cols))})
                ON CONFLICT (product_code) DO UPDATE SET {updates}, updated_at = NOW()
                """,
                records,
            )
        conn.commit()


# ---------------------------------------------------------------------------
# 計算処理
# ---------------------------------------------------------------------------
def recalc(df: pd.DataFrame) -> pd.DataFrame:
    """需要予測・店頭在庫から不足数を計算する(出庫依頼数・メーカー発注は手入力)"""
    df = df.copy()
    df["不足数"] = (df["需要予測"] - df["店頭在庫"]).clip(lower=0)
    return df


def highlight_shortage(df):
    """不足数 > 0 のセルだけを色付けした Styler を返す(表示用。DBには影響しない)"""
    return df.style.map(
        lambda v: SHORTAGE_STYLE if v > 0 else "",
        subset=["不足数"],
    )


def validate(df: pd.DataFrame) -> list[str]:
    errors = []
    codes = df["商品コード"].fillna("").astype(str).str.strip()
    if (codes == "").any():
        errors.append("商品コードが空の行があります。")
    if codes[codes != ""].duplicated().any():
        errors.append("商品コードが重複している行があります。")
    if df["商品名"].fillna("").astype(str).str.strip().eq("").any():
        errors.append("商品名が空の行があります。")
    return errors


# ---------------------------------------------------------------------------
# データ取得
# ---------------------------------------------------------------------------
def reload_from_db():
    st.session_state.plan_df = load_from_db(pool)
    st.session_state.editor_ver = st.session_state.get("editor_ver", 0) + 1


def apply_edits():
    """表の編集内容を反映し、自動計算オンなら計算列を即時更新する"""
    state = st.session_state[f"plan_{st.session_state.editor_ver}"]
    df = st.session_state.plan_df.copy()
    for pos, changes in state["edited_rows"].items():
        for col, val in changes.items():
            df.at[df.index[int(pos)], col] = val
    df = df.drop(df.index[state["deleted_rows"]])
    if state["added_rows"]:
        df = pd.concat([df, pd.DataFrame(state["added_rows"])], ignore_index=True)
    df = df.reindex(columns=list(COLUMNS.keys())).reset_index(drop=True)
    df[QTY_COLS] = df[QTY_COLS].fillna(0).astype(int)
    if st.session_state.auto_calc:
        df = recalc(df)
    st.session_state.plan_df = df
    st.session_state.editor_ver += 1


try:
    pool = get_pool()
    if "plan_df" not in st.session_state:
        reload_from_db()
except Exception as e:
    st.error(f"Lakebase からのデータ取得に失敗しました。環境変数やテーブル名・権限設定を確認してください。\n詳細: {e}")
    st.stop()

# ---------------------------------------------------------------------------
# メイン画面
# ---------------------------------------------------------------------------
st.title("📦 1月の店舗在庫・出庫依頼管理 (Lakebase連携)")
st.caption("表の中で直接編集し、「Lakebase に保存」を押すとテーブルに反映されます。行の追加・削除もできます。")
if st.session_state.pop("saved", False):
    st.success("Lakebase のテーブルを更新しました！")

auto_calc = st.toggle(
    "不足数を自動計算する", value=True, key="auto_calc",
    help="オンのときは「需要予測 − 店頭在庫」で不足数を自動計算します。編集できるのは✍️の付いた出庫依頼数・メーカー発注の2列のみです。",
)
if auto_calc:
    st.session_state.plan_df = recalc(st.session_state.plan_df)

st.data_editor(
    highlight_shortage(st.session_state.plan_df),
    hide_index=True, use_container_width=True, num_rows="dynamic",
    key=f"plan_{st.session_state.editor_ver}", on_change=apply_edits,
    # 手入力2列(出庫依頼数・メーカー発注)以外はすべて変更不可
    disabled=LOCKED_COLS,
    column_config={
        "商品コード": st.column_config.TextColumn(required=True, width=COL_WIDTH),
        "商品名": st.column_config.TextColumn(required=True, width=COL_WIDTH),
        **{c: st.column_config.NumberColumn(
               f"{HAND_INPUT_MARK} {c}" if c in HAND_INPUT_COLS else c,
               min_value=0, step=1, default=0, required=True,
               width=HAND_INPUT_WIDTH if c in HAND_INPUT_COLS else COL_WIDTH)
           for c in QTY_COLS},
    },
)
edited = st.session_state.plan_df

c1, c2, c3 = st.columns(3)
c1.metric("不足数 合計", f"{edited['不足数'].sum():,} 個")
c2.metric("倉庫への出庫依頼 合計", f"{edited['出庫依頼数'].sum():,} 個")
c3.metric("メーカー発注 合計", f"{edited['メーカー発注'].sum():,} 個",
          f"{(edited['メーカー発注'] > 0).sum()} 商品", delta_color="inverse")

if auto_calc:
    st.caption("計算式: 不足数 = 需要予測 − 店頭在庫(出庫依頼数・メーカー発注は手入力)")

b1, b2, _ = st.columns([1, 1, 4])
if b1.button("Lakebase に保存", type="primary"):
    errors = validate(edited)
    if errors:
        for msg in errors:
            st.error(msg)
    else:
        save_to_db(pool, edited)
        reload_from_db()
        st.session_state.saved = True
        st.rerun()
#if b2.button("↩️ 編集を取り消して再読み込み"):
 #   reload_from_db()
  #  st.rerun()

# ---------------------------------------------------------------------------
# 不足商品チャート(不足数 > 0 の商品だけを横棒グラフで表示)
# ---------------------------------------------------------------------------
shortage_df = edited[edited["不足数"] > 0]
if shortage_df.empty:
    st.success("不足している商品はありません。")
else:
    st.subheader("不足商品の店頭在庫と不足数")
    chart_df = shortage_df[["店頭在庫", "不足数"]].copy()
    chart_df.index = shortage_df["商品名"]
    st.bar_chart(
        chart_df,
        horizontal=True,
        stack=False,
        color=["#4c78a8", "#e45756"],  # 店頭在庫=青、不足数=赤
    )


