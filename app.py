import os
from pathlib import Path
import sqlite3
from datetime import date, timedelta, datetime
from typing import Tuple, List, Dict, Any, Optional, Union

from flask import Flask, request, jsonify
from flask_cors import CORS

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / 'data' / 'sales.db'

ALLOWED_STORES = [
    "CarTread",
    "PadPalette",
    "LOVINGCAR",
    "HY CUTE SHOP",
    "MATNATION",
    "CuteNest Home Slippers",
]
_STORE_INDEX = {store.lower(): store for store in ALLOWED_STORES}

app = Flask(__name__)
CORS(app)


def parse_date_string(value: Union[str, date, datetime, None]) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()

    raw = str(value).strip()
    if not raw:
        return None

    # quick ISO check
    try:
        return datetime.fromisoformat(raw).date().isoformat()
    except ValueError:
        pass

    for fmt in ('%Y-%m-%d', '%Y/%m/%d', '%Y.%m.%d', '%Y%m%d', '%Y-%m-%d %H:%M:%S', '%Y/%m/%d %H:%M:%S'):
        try:
            return datetime.strptime(raw, fmt).date().isoformat()
        except ValueError:
            continue

    if '年' in raw and '月' in raw and '日' in raw:
        cleaned = raw.replace('年', '-').replace('月', '-').replace('日', '')
        try:
            return datetime.strptime(cleaned, '%Y-%m-%d').date().isoformat()
        except ValueError:
            pass

    return None


def init_db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS sales (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                product_name TEXT NOT NULL,
                store_name TEXT NOT NULL DEFAULT '默认店铺',
                quantity INTEGER NOT NULL,
                unit_price REAL NOT NULL,
                total_price REAL NOT NULL
            )
            """
        )
        columns = {row[1] for row in conn.execute('PRAGMA table_info(sales)').fetchall()}
        if 'store_name' not in columns:
            conn.execute("ALTER TABLE sales ADD COLUMN store_name TEXT NOT NULL DEFAULT '默认店铺'")
            conn.execute("UPDATE sales SET store_name = '默认店铺' WHERE store_name IS NULL OR store_name = ''")
            conn.commit()
        if 'product_name' in columns:
            conn.execute("UPDATE sales SET product_name = COALESCE(product_name, '未填写')")
            conn.execute("UPDATE sales SET unit_price = COALESCE(unit_price, 0)")
            conn.execute("UPDATE sales SET total_price = COALESCE(total_price, quantity * unit_price)")
            conn.commit()
        rows = conn.execute('SELECT id, date FROM sales').fetchall()
        for row in rows:
            normalized = parse_date_string(row[1])
            if normalized and normalized != row[1]:
                conn.execute('UPDATE sales SET date = ? WHERE id = ?', (normalized, row[0]))
        conn.commit()
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                action TEXT NOT NULL,
                detail TEXT NOT NULL,
                sale_id INTEGER,
                created_at TEXT NOT NULL DEFAULT (datetime('now'))
            )
            """
        )
        log_columns = {row[1] for row in conn.execute('PRAGMA table_info(logs)').fetchall()}
        if 'sale_id' not in log_columns:
            conn.execute('ALTER TABLE logs ADD COLUMN sale_id INTEGER')
            conn.commit()


def write_log(action: str, detail: str, sale_id: Optional[int] = None) -> None:
    timestamp = datetime.utcnow().isoformat(timespec='seconds')
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            'INSERT INTO logs (action, detail, sale_id, created_at) VALUES (?, ?, ?, ?)',
            (action, detail, sale_id, timestamp)
        )
        conn.commit()


def normalize_store(store_name: str) -> Tuple[bool, str, str]:
    if not store_name:
        return False, '店铺名称不能为空', ''
    key = store_name.strip().lower()
    if key in _STORE_INDEX:
        return True, '', _STORE_INDEX[key]
    # 尝试模糊匹配
    for candidate in ALLOWED_STORES:
        if candidate.lower() == key:
            return True, '', candidate
    return False, f"店铺名称无效，可选值: {', '.join(ALLOWED_STORES)}", ''


def get_range_filter(range_key: str, start_date: str = None, end_date: str = None):
    if start_date and end_date:
        start_norm = parse_date_string(start_date)
        end_norm = parse_date_string(end_date)
        if not start_norm or not end_norm:
            return '', [], '7'
        if start_norm > end_norm:
            start_norm, end_norm = end_norm, start_norm
        return 'WHERE date BETWEEN ? AND ?', [start_norm, end_norm], 'custom'

    range_key = (range_key or '7').lower()
    if range_key not in {'7', '30', 'all'}:
        range_key = '7'
    if range_key == 'all':
        return '', [], range_key
    days = int(range_key)
    start_day = date.today() - timedelta(days=days - 1)
    return 'WHERE date >= ?', [start_day.isoformat()], range_key


def validate_payload(payload: Dict[str, Any]) -> Tuple[bool, str, Dict[str, Any]]:
    required_fields = ['date', 'quantity']
    if not payload:
        return False, '请求数据为空', {}
    missing = [field for field in required_fields if field not in payload]
    if missing:
        return False, f"缺少字段: {', '.join(missing)}", {}
    try:
        quantity = int(payload['quantity'])
    except (TypeError, ValueError):
        return False, '数量格式不正确，应为整数', {}
    if quantity < 0:
        return False, '数量必须为非负整数', {}

    store_name = payload.get('store_name', '')
    ok, msg, normalized_store = normalize_store(store_name or ALLOWED_STORES[0])
    if not ok:
        return False, msg, {}

    normalized_date = parse_date_string(str(payload['date']))
    if not normalized_date:
        return False, '日期格式不正确，应为 YYYY-MM-DD', {}

    record = {
        'date': normalized_date,
        'store_name': normalized_store,
        'quantity': quantity,
        'product_name': payload.get('product_name') or '未填写',
        'unit_price': float(payload.get('unit_price') or 0),
    }
    record['total_price'] = record['quantity'] * record['unit_price']
    return True, '', record


@app.route('/api/sales', methods=['GET'])
def list_sales():
    range_key = request.args.get('range', '7')
    start_date = request.args.get('start')
    end_date = request.args.get('end')
    where_clause, params, _ = get_range_filter(range_key, start_date, end_date)
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            f'SELECT id, date, store_name, quantity FROM sales {where_clause} ORDER BY date DESC, id DESC',
            params
        ).fetchall()
        data = [dict(row) for row in rows]
    return jsonify({'data': data})


@app.route('/api/sales', methods=['POST'])
def add_sale():
    payload = request.get_json(force=True, silent=True) or {}
    valid, msg, record = validate_payload(payload)
    if not valid:
        return jsonify({'error': msg}), 400
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.execute(
            'INSERT INTO sales (date, product_name, store_name, quantity, unit_price, total_price) VALUES (?, ?, ?, ?, ?, ?)',
            (
                record['date'],
                record['product_name'],
                record['store_name'],
                record['quantity'],
                record['unit_price'],
                record['total_price'],
            )
        )
        sale_id = cursor.lastrowid
        conn.commit()
    write_log('单条新增', f"{record['date']} | {record['store_name']} | {record['quantity']}", sale_id)
    return jsonify({'message': '新增成功', 'id': sale_id}), 201


@app.route('/api/sales/bulk', methods=['POST'])
def bulk_add_sales():
    payload = request.get_json(force=True, silent=True) or {}
    records = payload.get('records')
    if not isinstance(records, list) or not records:
        return jsonify({'error': 'records 字段不能为空，应为数组'}), 400

    normalized: List[Dict[str, Any]] = []
    errors: List[Dict[str, Any]] = []
    for idx, item in enumerate(records, start=1):
        valid, msg, record = validate_payload(item)
        if valid:
            normalized.append(record)
        else:
            errors.append({'index': idx, 'error': msg, 'data': item})

    if not normalized:
        return jsonify({'error': '所有记录校验失败', 'details': errors}), 400

    inserted_ids: List[int] = []
    with sqlite3.connect(DB_PATH) as conn:
        conn.executemany(
            'INSERT INTO sales (date, product_name, store_name, quantity, unit_price, total_price) VALUES (?, ?, ?, ?, ?, ?)',
            [
                (
                    record['date'],
                    record['product_name'],
                    record['store_name'],
                    record['quantity'],
                    record['unit_price'],
                    record['total_price'],
                )
                for record in normalized
            ]
        )
        conn.commit()
        if normalized:
            rows = conn.execute(
                'SELECT id FROM sales ORDER BY id DESC LIMIT ?',
                (len(normalized),)
            ).fetchall()
            inserted_ids = [row[0] for row in reversed(rows)]
    if normalized:
        detail = f"成功 {len(normalized)} 条, 失败 {len(errors)} 条"
        write_log('批量导入', detail)
        for idx, log_data in enumerate(normalized):
            if idx < len(inserted_ids):
                write_log('批量记录', f"{log_data['date']} | {log_data['store_name']} | {log_data['quantity']}", inserted_ids[idx])

    return jsonify({
        'message': '批量导入完成',
        'success_count': len(normalized),
        'failed': errors,
    })


@app.route('/api/sales/<int:sale_id>', methods=['DELETE'])
def delete_sale(sale_id):
    with sqlite3.connect(DB_PATH) as conn:
        cursor = conn.execute('DELETE FROM sales WHERE id = ?', (sale_id,))
        conn.commit()
        if cursor.rowcount == 0:
            return jsonify({'error': '记录不存在'}), 404
    write_log('删除', f'ID={sale_id}', sale_id)
    return jsonify({'message': '删除成功'})


@app.route('/api/statistics', methods=['GET'])
def get_statistics():
    range_key = request.args.get('range', '7')
    start_date = request.args.get('start')
    end_date = request.args.get('end')
    where_clause, params, range_key = get_range_filter(range_key, start_date, end_date)
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        total_values = conn.execute(
            f'SELECT COUNT(*) as count, SUM(quantity) as total_quantity FROM sales {where_clause}',
            params
        ).fetchone()
        per_store = conn.execute(
            f'SELECT store_name, SUM(quantity) as total_quantity '
            f'FROM sales {where_clause} GROUP BY store_name ORDER BY total_quantity DESC',
            params
        ).fetchall()

    total_quantity = total_values['total_quantity'] or 0
    count = total_values['count'] or 0

    return jsonify({
        'range': range_key,
        'summary': {
            'count': count,
            'total_quantity': total_quantity,
        },
        'by_store': [
            {
                'store_name': row['store_name'],
                'total_quantity': row['total_quantity'] or 0
            }
            for row in per_store
        ]
    })


@app.route('/api/metrics/trend', methods=['GET'])
def get_trend_metrics():
    range_key = request.args.get('range', '7')
    start_date = request.args.get('start')
    end_date = request.args.get('end')
    where_clause, params, range_key = get_range_filter(range_key, start_date, end_date)
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            f'SELECT date, store_name, SUM(quantity) as total_quantity '
            f'FROM sales {where_clause} GROUP BY date, store_name ORDER BY date, store_name',
            params
        ).fetchall()

    # 统计日期列表
    unique_dates = sorted({row['date'] for row in rows})
    datasets = {store: [0] * len(unique_dates) for store in ALLOWED_STORES}
    date_index = {date_key: idx for idx, date_key in enumerate(unique_dates)}

    for row in rows:
        date_key = row['date']
        store = row['store_name']
        if store not in datasets:
            datasets[store] = [0] * len(unique_dates)
        idx = date_index[date_key]
        datasets[store][idx] = row['total_quantity'] or 0

    points = {
        'dates': unique_dates,
        'series': [
            {
                'store_name': store,
                'values': datasets[store]
            }
            for store in ALLOWED_STORES if any(datasets[store])
        ]
    }

    return jsonify({'range': range_key, 'points': points})


@app.route('/api/metrics/store', methods=['GET'])
def get_store_metrics():
    range_key = request.args.get('range', '7')
    start_date = request.args.get('start')
    end_date = request.args.get('end')
    where_clause, params, range_key = get_range_filter(range_key, start_date, end_date)
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            f'SELECT store_name, SUM(quantity) as total_quantity '
            f'FROM sales {where_clause} GROUP BY store_name ORDER BY total_quantity DESC',
            params
        ).fetchall()
    items = [
        {
            'store_name': row['store_name'],
            'total_quantity': row['total_quantity'] or 0,
        }
        for row in rows
    ]
    return jsonify({'range': range_key, 'stores': items})


@app.route('/api/metrics/overall', methods=['GET'])
def get_overall_metrics():
    range_key = request.args.get('range', '7')
    start_date = request.args.get('start')
    end_date = request.args.get('end')
    where_clause, params, range_key = get_range_filter(range_key, start_date, end_date)
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            f'SELECT date, SUM(quantity) as total_quantity '
            f'FROM sales {where_clause} GROUP BY date ORDER BY date',
            params
        ).fetchall()

    cumulative = 0
    points = []
    for row in rows:
        qty = row['total_quantity'] or 0
        cumulative += qty
        points.append({
            'date': row['date'],
            'total_quantity': qty,
            'cumulative_quantity': cumulative,
        })

    return jsonify({'range': range_key, 'points': points})


@app.route('/api/logs', methods=['GET'])
def list_logs():
    limit = int(request.args.get('limit', 20))
    if limit <= 0 or limit > 200:
        limit = 20
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            'SELECT id, action, detail, sale_id, created_at FROM logs ORDER BY id DESC LIMIT ?',
            (limit,)
        ).fetchall()
    data = [dict(row) for row in rows]
    return jsonify({'data': data})


@app.route('/api/logs/<int:log_id>', methods=['DELETE'])
def delete_log_entry(log_id: int):
    with sqlite3.connect(DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        log_row = conn.execute('SELECT sale_id FROM logs WHERE id = ?', (log_id,)).fetchone()
        if not log_row:
            return jsonify({'error': '日志不存在'}), 404
        conn.execute('DELETE FROM logs WHERE id = ?', (log_id,))
        sale_id = log_row['sale_id']
        removed_sale = False
        if sale_id:
            cursor = conn.execute('DELETE FROM sales WHERE id = ?', (sale_id,))
            removed_sale = cursor.rowcount > 0
        conn.commit()
    return jsonify({'message': '日志已删除', 'sale_removed': removed_sale})


if __name__ == '__main__':
    init_db()
    port = int(os.environ.get('PORT', 5000))
    app.run(host='0.0.0.0', port=port, debug=True)
