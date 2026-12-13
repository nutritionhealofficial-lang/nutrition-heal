import html
from pathlib import Path
import subprocess

code_path = Path(r"c:\Users\SHUBHAM\Desktop\nutritionheal\app.py")
code_content = code_path.read_text(encoding="utf-8")

lines = code_content.splitlines()
formatted_lines = []
for i, line in enumerate(lines, 1):
    escaped_line = html.escape(line)
    formatted_lines.append(f'<tr><td class="ln">{i}</td><td class="code">{escaped_line}</td></tr>')

table_content = "\n".join(formatted_lines)

html_template = f"""<!DOCTYPE html>
<html>
<head>
<meta charset="utf-8">
<title>NutritionHeal - Complete Python Code</title>
<style>
    @page {{
        size: A4;
        margin: 12mm 10mm 12mm 10mm;
    }}
    body {{
        font-family: 'Consolas', 'Courier New', monospace;
        background-color: #ffffff;
        color: #1e293b;
        margin: 0;
        padding: 0;
        font-size: 8pt;
        line-height: 1.35;
    }}
    .header {{
        font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
        background: linear-gradient(135deg, #15803d, #166534);
        color: white;
        padding: 16px 20px;
        border-radius: 8px;
        margin-bottom: 16px;
    }}
    .header h1 {{
        margin: 0;
        font-size: 16pt;
        font-weight: 800;
    }}
    .header p {{
        margin: 4px 0 0;
        font-size: 9pt;
        opacity: 0.9;
    }}
    table {{
        width: 100%;
        border-collapse: collapse;
    }}
    td {{
        vertical-align: top;
        padding: 1px 4px;
        white-space: pre-wrap;
        word-break: break-all;
    }}
    td.ln {{
        width: 45px;
        text-align: right;
        color: #94a3b8;
        user-select: none;
        padding-right: 10px;
        border-right: 1.5px solid #e2e8f0;
        font-weight: 600;
    }}
    td.code {{
        padding-left: 10px;
        color: #0f172a;
    }}
</style>
</head>
<body>
    <div class="header">
        <h1>🥗 NutritionHeal — Complete Python Web App Code</h1>
        <p>File: app.py • Streamlit + SQLite Nutrition Intelligence Web Application • Total Lines: {len(lines)}</p>
    </div>
    <table>
        {table_content}
    </table>
</body>
</html>"""

html_path = Path(r"c:\Users\SHUBHAM\Desktop\nutritionheal\NutritionHeal_Code.html")
html_path.write_text(html_template, encoding="utf-8")
print(f"HTML generated at: {html_path}")

pdf_path = Path(r"c:\Users\SHUBHAM\Desktop\nutritionheal\NutritionHeal_Complete_Code.pdf")
edge_exe = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

cmd = [
    edge_exe,
    "--headless",
    "--disable-gpu",
    f"--print-to-pdf={pdf_path}",
    str(html_path)
]
res = subprocess.run(cmd, capture_output=True, text=True)
print("Return code:", res.returncode)

if pdf_path.exists():
    size_kb = round(pdf_path.stat().st_size / 1024, 1)
    print(f"SUCCESS: PDF created at {pdf_path} ({size_kb} KB)")
else:
    print("FAILED: PDF not created")
