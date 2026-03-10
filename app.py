from flask import Flask, render_template, request, redirect, url_for, flash, send_file
import pandas as pd
import os
import io
from sqlalchemy import create_engine, text
from datetime import datetime

app = Flask(__name__)
app.secret_key = "sentinel_pro_fix_v7"
UPLOAD_FOLDER = 'uploads'
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

# 建议固定一个数据库名，防止更新代码后数据“消失”
engine = create_engine('sqlite:///sentinel_pro_main.db')


def init_db():
    with engine.connect() as conn:
        conn.execute(text("""CREATE TABLE IF NOT EXISTS t_person
                             (
                                 id_number
                                 TEXT
                                 PRIMARY
                                 KEY,
                                 name
                                 TEXT,
                                 phone_number
                                 TEXT,
                                 id_type
                                 TEXT,
                                 address
                                 TEXT,
                                 spouse_name
                                 TEXT,
                                 spouse_phone
                                 TEXT,
                                 risk_level
                                 TEXT
                                 DEFAULT
                                 '低',
                                 risk_score
                                 INTEGER
                                 DEFAULT
                                 0
                             )"""))
        conn.execute(text("CREATE TABLE IF NOT EXISTS t_device (device_code TEXT PRIMARY KEY, location TEXT)"))
        conn.execute(text("""CREATE TABLE IF NOT EXISTS t_alarm_record
                             (
                                 id
                                 INTEGER
                                 PRIMARY
                                 KEY
                                 AUTOINCREMENT,
                                 id_number
                                 TEXT,
                                 device_code
                                 TEXT,
                                 alarm_time
                                 TEXT,
                                 id_type
                                 TEXT
                             )"""))
        conn.commit()


init_db()


@app.route('/')
def index():
    with engine.connect() as conn:
        stats_raw = conn.execute(text("SELECT risk_level, COUNT(*) FROM t_person GROUP BY risk_level")).fetchall()
        stats = {row[0]: row[1] for row in stats_raw}
        total_p = conn.execute(text("SELECT COUNT(*) FROM t_person")).scalar() or 0
        total_d = conn.execute(text("SELECT COUNT(*) FROM t_device")).scalar() or 0
        high_risk = stats.get('高', 0)

        current_time = datetime.now().strftime("%Y-%m-%d %H:%M")
        summary_text = f"系统运行中。当前已登记重点人员 <b>{total_p}</b> 名，关联卡口 <b>{total_d}</b> 台。"
        analysis_desc = f"⚠️ <b>预警：</b>检测到 {high_risk} 名高风险人员。" if high_risk > 0 else "✅ 态势平稳。"

    return render_template('index.html', stats=stats, total_p=total_p, total_d=total_d,
                           summary_text=summary_text, analysis_desc=analysis_desc)


@app.route('/upload', methods=['POST'])
def upload():
    f = request.files.get('file')
    if not f: return redirect('/')
    path = os.path.join(UPLOAD_FOLDER, f.filename);
    f.save(path)
    try:
        try:
            df = pd.read_csv(path, encoding='gbk')
        except:
            df = pd.read_csv(path, encoding='utf-8-sig')
        df.columns = [c.strip() for c in df.columns]
        data = df[['证件号码', '告警设备', '告警时间', '证件类型']].copy()
        data.columns = ['id_number', 'device_code', 'alarm_time', 'id_type']
        data.to_sql('t_alarm_record', con=engine, if_exists='append', index=False)
        with engine.connect() as conn:
            for _, row in data.iterrows():
                conn.execute(
                    text("INSERT OR IGNORE INTO t_person (id_number, id_type, name) VALUES (:n, :t, '待补全')"),
                    {"n": row.id_number, "t": row.id_type})
                conn.execute(text("INSERT OR IGNORE INTO t_device (device_code, location) VALUES (:c, '待标注位置')"),
                             {"c": row.device_code})
            sql = "SELECT id_number, COUNT(DISTINCT device_code) as d_count FROM t_alarm_record GROUP BY id_number"
            for r in conn.execute(text(sql)).fetchall():
                score, level = r.d_count * 10, ("高" if r.d_count >= 5 else ("中" if r.d_count >= 3 else "低"))
                conn.execute(text("UPDATE t_person SET risk_score=:s, risk_level=:l WHERE id_number=:n"),
                             {"s": score, "l": level, "n": r.id_number})
            conn.commit()
        flash(f"成功导入 {len(data)} 条数据", "success")
    except Exception as e:
        flash(f"导入失败: {e}", "danger")
    return redirect('/')


@app.route('/persons', methods=['GET', 'POST'])
def persons():
    query = request.args.get('q', '').strip()
    with engine.connect() as conn:
        if request.method == 'POST':
            d = request.form
            conn.execute(text("""UPDATE t_person
                                 SET name=:n,
                                     phone_number=:p,
                                     address=:a,
                                     spouse_name=:sn,
                                     spouse_phone=:sp
                                 WHERE id_number = :id"""),
                         {"n": d['name'], "p": d['phone'], "a": d['address'], "sn": d['s_name'], "sp": d['s_phone'],
                          "id": d['id_num']})
            conn.commit()
            flash("更新成功", "success")
            return redirect(url_for('persons', q=query))

        # 核心修复：更严谨的搜索 SQL
        sql = "SELECT * FROM t_person"
        if query:
            sql += " WHERE name LIKE :q OR id_number LIKE :q OR phone_number LIKE :q"
            res = conn.execute(text(sql), {"q": f"%{query}%"}).mappings().all()
        else:
            res = conn.execute(text(sql + " ORDER BY risk_score DESC")).mappings().all()

    return render_template('persons.html', persons=res, search_q=query)


@app.route('/trajectory')
def trajectory():
    id_number = request.args.get('id_number', '').strip()
    if not id_number:
        flash("缺少证件号参数", "warning")
        return redirect(url_for('persons'))

    exclude_raw = request.args.getlist('exclude')
    exclude_list = []
    seen = set()
    for x in exclude_raw:
        x = (x or '').strip()
        if x and x not in seen:
            exclude_list.append(x)
            seen.add(x)

    def build_exclude_clause(device_codes: list[str]):
        if not device_codes:
            return "", {}
        placeholders = []
        params = {}
        for i, code in enumerate(device_codes):
            k = f"ex{i}"
            placeholders.append(f":{k}")
            params[k] = code
        return f" AND ar.device_code NOT IN ({', '.join(placeholders)})", params

    def fmt_alarm_time(v):
        if v is None:
            return ""
        s = str(v).strip()
        if not s:
            return ""
        # 支持 sqlite 中的 TEXT 时间，统一展示为 YYYY-MM-DD HH:MM:SS
        try:
            dt = datetime.fromisoformat(s)
            return dt.strftime("%Y-%m-%d %H:%M:%S")
        except Exception:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M"):
                try:
                    dt = datetime.strptime(s, fmt)
                    return dt.strftime("%Y-%m-%d %H:%M:%S")
                except Exception:
                    pass
        return s

    with engine.connect() as conn:
        person = conn.execute(text("SELECT * FROM t_person WHERE id_number = :id"), {"id": id_number}).mappings().first()
        if not person:
            flash("未找到该人员", "warning")
            return redirect(url_for('persons'))

        device_list = conn.execute(text("""
            SELECT DISTINCT ar.device_code,
                   COALESCE(d.location, '') AS location
            FROM t_alarm_record ar
            LEFT JOIN t_device d ON d.device_code = ar.device_code
            WHERE ar.id_number = :id
            ORDER BY ar.device_code ASC
        """), {"id": id_number}).mappings().all()

        exclude_clause, exclude_params = build_exclude_clause(exclude_list)
        params = {"id": id_number, **exclude_params}

        summary_rows_raw = conn.execute(text(f"""
            SELECT ar.device_code,
                   COALESCE(d.location, '') AS location,
                   COUNT(*) AS alarm_count,
                   MIN(ar.alarm_time) AS first_time,
                   MAX(ar.alarm_time) AS last_time
            FROM t_alarm_record ar
            LEFT JOIN t_device d ON d.device_code = ar.device_code
            WHERE ar.id_number = :id
              {exclude_clause}
            GROUP BY ar.device_code, d.location
            ORDER BY alarm_count DESC, ar.device_code ASC
        """), params).mappings().all()

        detail_rows_raw = conn.execute(text(f"""
            SELECT ar.alarm_time,
                   ar.device_code,
                   COALESCE(d.location, '') AS location,
                   ar.id_type
            FROM t_alarm_record ar
            LEFT JOIN t_device d ON d.device_code = ar.device_code
            WHERE ar.id_number = :id
              {exclude_clause}
            ORDER BY ar.alarm_time ASC
        """), params).mappings().all()

    summary_rows = []
    for r in summary_rows_raw:
        d = dict(r)
        d['first_time'] = fmt_alarm_time(d.get('first_time'))
        d['last_time'] = fmt_alarm_time(d.get('last_time'))
        summary_rows.append(d)

    detail_rows = []
    for r in detail_rows_raw:
        d = dict(r)
        d['alarm_time'] = fmt_alarm_time(d.get('alarm_time'))
        detail_rows.append(d)

    return render_template(
        'trajectory.html',
        person=person,
        id_number=id_number,
        device_list=device_list,
        exclude_list=exclude_list,
        summary_rows=summary_rows,
        detail_rows=detail_rows,
    )


@app.route('/devices', methods=['GET', 'POST'])
def devices():
    query = request.args.get('q', '').strip()
    with engine.connect() as conn:
        if request.method == 'POST':
            d = request.form
            conn.execute(text("UPDATE t_device SET location=:l WHERE device_code=:c"),
                         {"l": d['location'], "c": d['code']})
            conn.commit()
            return redirect(url_for('devices', q=query))

        sql = "SELECT * FROM t_device"
        if query:
            sql += " WHERE device_code LIKE :q OR location LIKE :q"
            res = conn.execute(text(sql), {"q": f"%{query}%"}).mappings().all()
        else:
            res = conn.execute(text(sql + " ORDER BY device_code ASC")).mappings().all()

    return render_template('devices.html', devices=res, search_q=query)


@app.route('/export')
def export():
    with engine.connect() as conn:
        df = pd.read_sql("SELECT * FROM t_person", conn)
    output = io.BytesIO();
    df.to_excel(output, index=False, engine='openpyxl');
    output.seek(0)
    return send_file(output, as_attachment=True, download_name='研判清单.xlsx')


if __name__ == '__main__':
    app.run(debug=True, port=5000)