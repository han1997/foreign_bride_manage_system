from flask import Flask, render_template, request, redirect, url_for, flash, send_file
import pandas as pd
import os
import io
from sqlalchemy import create_engine, text
from datetime import datetime

app = Flask(__name__)
app.secret_key = "sentinel_final_pro_v4"
UPLOAD_FOLDER = 'uploads'
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

engine = create_engine('sqlite:///warning_system_v4.db')

def init_db():
    with engine.connect() as conn:
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS t_person (
                id_number TEXT PRIMARY KEY, name TEXT, phone_number TEXT,
                id_type TEXT, address TEXT, spouse_name TEXT, spouse_phone TEXT,
                risk_level TEXT DEFAULT '低', risk_score INTEGER DEFAULT 0
            )"""))
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS t_device (
                device_code TEXT PRIMARY KEY, location TEXT, status TEXT DEFAULT '在线'
            )"""))
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS t_alarm_record (
                id INTEGER PRIMARY KEY AUTOINCREMENT, id_number TEXT,
                device_code TEXT, alarm_time TEXT, id_type TEXT
            )"""))
        conn.commit()

init_db()

@app.route('/')
def index():
    with engine.connect() as conn:
        # 获取统计数据
        stats_raw = conn.execute(text("SELECT risk_level, COUNT(*) FROM t_person GROUP BY risk_level")).fetchall()
        stats = {row[0]: row[1] for row in stats_raw}
        total_p = conn.execute(text("SELECT COUNT(*) FROM t_person")).scalar() or 0
        total_d = conn.execute(text("SELECT COUNT(*) FROM t_device")).scalar() or 0
        high_risk_count = stats.get('高', 0)

        # --- 生成文字汇总描述 ---
        current_time = datetime.now().strftime("%Y-%m-%d %H:%M")
        summary_text = f"截至 {current_time}，系统运行状态良好。当前监控库内共有重点人员 <b>{total_p}</b> 名，分布在 <b>{total_d}</b> 个活跃采集终端区域。"

        if high_risk_count > 0:
            analysis_desc = f"⚠️ <b>预警提示：</b>检测到 <b>{high_risk_count}</b> 名高风险人员（分值≥50），建议立即查看档案中心进行深度研判。其中，'中'与'高'风险占比合计达 <b>{int((stats.get('中',0)+high_risk_count)/total_p*100) if total_p>0 else 0}%</b>。"
        else:
            analysis_desc = "✅ <b>态势平稳：</b>目前暂未发现触发高频告警阈值的人员，系统处于绿色安全运行级别。"

    return render_template('index.html', stats=stats, total_p=total_p, total_d=total_d,
                           summary_text=summary_text, analysis_desc=analysis_desc)

# --- 其余上传、管理、导出逻辑保持一致 ---
@app.route('/upload', methods=['POST'])
def upload():
    f = request.files.get('file');
    if not f: return redirect('/')
    path = os.path.join(UPLOAD_FOLDER, f.filename); f.save(path)
    try:
        try: df = pd.read_csv(path, encoding='gbk')
        except: df = pd.read_csv(path, encoding='utf-8-sig')
        df.columns = [c.strip() for c in df.columns]
        data = df[['证件号码', '告警设备', '告警时间', '证件类型']].copy()
        data.columns = ['id_number', 'device_code', 'alarm_time', 'id_type']
        data.to_sql('t_alarm_record', con=engine, if_exists='append', index=False)
        with engine.connect() as conn:
            for _, row in data.iterrows():
                conn.execute(text("INSERT OR IGNORE INTO t_person (id_number, id_type, name) VALUES (:n, :t, '待完善')"),
                             {"n":row.id_number, "t":row.id_type})
                conn.execute(text("INSERT OR IGNORE INTO t_device (device_code, location) VALUES (:c, '自动识别位置')"),
                             {"c":row.device_code})
            # 计算风险分数
            sql = "SELECT id_number, COUNT(DISTINCT device_code) as d_count FROM t_alarm_record GROUP BY id_number"
            for r in conn.execute(text(sql)).fetchall():
                score = r.d_count * 10
                level = "高" if r.d_count >= 5 else ("中" if r.d_count >= 3 else "低")
                conn.execute(text("UPDATE t_person SET risk_score=:s, risk_level=:l WHERE id_number=:n"),
                             {"s":score, "l":level, "n":r.id_number})
            conn.commit()
        flash("数据同步及风险画像重构完成")
    except Exception as e: flash(f"导入异常: {e}")
    return redirect('/')

@app.route('/persons', methods=['GET', 'POST'])
def persons():
    with engine.connect() as conn:
        if request.method == 'POST':
            d = request.form
            conn.execute(text("""UPDATE t_person SET name=:n, phone_number=:p, address=:a, 
                                spouse_name=:sn, spouse_phone=:sp WHERE id_number=:id"""),
                         {"n":d['name'], "p":d['phone'], "a":d['address'],
                          "sn":d['s_name'], "sp":d['s_phone'], "id":d['id_num']})
            conn.commit(); return redirect('/persons')
        res = conn.execute(text("SELECT * FROM t_person ORDER BY risk_score DESC")).mappings().all()
    return render_template('persons.html', persons=res)

@app.route('/export')
def export():
    with engine.connect() as conn:
        df = pd.read_sql("SELECT * FROM t_person", conn)
    output = io.BytesIO(); df.to_excel(output, index=False, engine='openpyxl'); output.seek(0)
    return send_file(output, as_attachment=True, download_name='研判清单.xlsx')

if __name__ == '__main__':
    app.run(debug=True, port=5000)