# 08 เปิด Streamlit Dashboard และอ่านกราฟ

**เป้าหมาย** เปิด Dashboard ที่รันบนเครื่องและเห็นผลจากข้อมูลจำลองโดยไม่ต้องใช้ Supabase ของกลุ่ม

**สิ่งที่ต้องมี** Python environment จากบท 02 สำหรับ Demo ที่ใช้กับบอท ให้ใช้ User ID ของผู้ทดสอบคนเดียวกับบท 03 ส่วนการทดลองหน้าจออย่างเดียวใช้ค่า owner จำลองด้านล่างได้

```powershell
$env:SPENDING_MODE = 'demo'
$env:SPENDING_OWNER_DISCORD_ID = '101'
$env:SPENDING_DEMO_DB = Join-Path $PWD.Path '.live-demo\beginner-demo.sqlite3'
$env:SPENDING_DEMO_RESET_ALLOWED = '0'
.\.venv\Scripts\python.exe -m services.demo init
.\.venv\Scripts\python.exe -m services.mvp_cli seed

$demoEntry = Join-Path $PWD.Path '.live-demo\dashboard_entry.py'
if (-not (Test-Path -LiteralPath $demoEntry)) {
@'
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from dashboard.app import main

main(allow_local_demo=True)
'@ | Set-Content -LiteralPath $demoEntry -Encoding ascii
}
.\.venv\Scripts\python.exe -m streamlit run $demoEntry --server.address 127.0.0.1
```

ชุดคำสั่งสร้างไฟล์เปิด Dashboard สำหรับ Demo ใน `.live-demo/` บนเครื่อง เพราะ `dashboard/app.py` ที่เปิดโดยตรงใช้เส้นทาง Production ตามค่าเริ่มต้น ไฟล์เปิด Demo เรียกฟังก์ชันเดิมด้วย `allow_local_demo=True` และอยู่ในโฟลเดอร์ที่ Git ไม่ติดตาม

ใช้ Terminal เดิมตลอดชุดคำสั่ง ค่า environment เหล่านี้จะไม่ย้ายไป Terminal อื่นโดยอัตโนมัติ ถ้าจะเปิดบอทในอีกหน้าต่าง ให้ตั้งโหมด, owner และพาธ SQLite ให้ตรงกันก่อนเริ่ม หากต้องเปลี่ยนเจ้าของหลัง init ให้สร้างไฟล์ Demo ชื่อใหม่แทนการแก้ฐานเดิม

เมื่อ Streamlit เริ่มทำงาน เปิด **Local URL** ที่แสดงใน Terminal ซึ่งปกติเป็น `http://127.0.0.1:8501` ในแถบซ้าย เลือกปี เดือน ช่วงวันที่ตามเวลาไทย และหมวดหมู่ ในหน้า **Overview** มีกล่องสรุปดังนี้

| ตัวชี้วัด | อ่านอย่างไร |
|---|---|
| ยอดรายจ่ายสุทธิ | รายจ่ายรวมลบยอดคืนเงินที่บันทึกในช่วงวันที่ |
| จำนวนรายจ่าย | นับรายการค่าใช้จ่าย เงินคืนแสดงแยก |
| ค่าเฉลี่ยต่อวัน | ยอดสุทธิหารด้วยจำนวนวันปฏิทินทั้งหมดในตัวกรอง |
| หมวดที่ใช้จ่ายสูงสุด | หมวดที่มียอดรายจ่ายรวมมากที่สุดก่อนหักคืนเงิน |

**Spending Trends** ใช้ดูแนวโน้มรายวันและยอดเดือนที่มีข้อมูล **Category Analysis** เปรียบเทียบสัดส่วนและอันดับหมวด **Transaction History** ค้นหาด้วยคำ หมวด วัน หรือยอดและเปิดหน้ารายการถัดไป **Monthly Comparison** ต้องมีข้อมูลถึงสองเดือนจึงเปรียบเทียบได้

ถ้าเป็น Dashboard Production ของกลุ่มที่มีสิทธิ์แล้ว ให้ใช้หน้า **Sign in** ด้วยบัญชี Supabase Auth ที่ผูกกับโปรไฟล์และหมวดของตนเอง RLS จำกัดข้อมูลที่มองเห็น ผลที่ได้ขึ้นกับบัญชีและวันที่ทำรายการ ไม่ต้องนำรหัสผ่าน PostgreSQL มาใส่หน้านี้ การใช้ project ใหม่ใน Production ยังคงติดข้อจำกัดในบท 05

**ผลที่คาดและวิธีตรวจ** เลือกวันที่วันนี้ตามเวลาไทยและเปิดทุกหมวด คำสั่ง seed สร้างสองรายการจำลอง ยอดรวม 165.50 บาทบนฐานใหม่ หาก Dashboard ว่าง ตรวจพาธฐาน, วัน, owner และตัวกรอง

**เมื่อผิดพลาด** ถ้าพอร์ตถูกใช้ ให้เพิ่ม `--server.port 8502` แล้วเปิด URL ที่ Terminal แสดง หยุด Dashboard ด้วย Ctrl+C ในหน้าต่างที่เปิดไว้ ถ้าเว็บยังใช้โค้ดเก่า ให้หยุดเฉพาะ Dashboard เดิมแล้วเปิดใหม่

**ภาพที่ควรจับ** Overview และ Transaction History ของฐาน Demo โดยปิดพาธเครื่อง

[รายละเอียด Dashboard](../DASHBOARD.md) · [ปัญหาที่พบบ่อย](11-troubleshooting.md)
