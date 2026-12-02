# 02 ดาวน์โหลดโค้ดและเตรียม Python

**เป้าหมาย** ได้โฟลเดอร์โครงการพร้อมไลบรารีของตัวเอง และเปิด Demo ที่ใช้ SQLite ซึ่งเป็นฐานข้อมูลไฟล์บนเครื่อง

**สิ่งที่ต้องมี** เครื่องมือจากบท 01 และโฟลเดอร์ที่บัญชี Windows เขียนได้ เช่น Documents หลีกเลี่ยงโฟลเดอร์ที่ซิงก์หรือแชร์อัตโนมัติเมื่อเก็บข้อมูล

ใน PowerShell ทำจากโฟลเดอร์แม่ที่ต้องการเก็บงาน

```powershell
git clone https://github.com/andyathiwat-1491/money-insight-bot.git
Set-Location .\money-insight-bot
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m pip check
```

`venv` แยกไลบรารีของโครงการจาก Python หลัก คู่มือนี้เรียก Python ใน `.venv` โดยตรงเพื่อใช้ได้แม้ PowerShell ปิดการรัน `Activate.ps1` เปิดโฟลเดอร์ด้วย **VS Code → File → Open Folder** แล้วเลือก `money-insight-bot` เปิด **Terminal → New Terminal** และรันคำสั่งจากโฟลเดอร์ที่มี `requirements.txt`

| โฟลเดอร์ | ใช้ทำอะไร |
|---|---|
| `discord_bot/` | คำสั่ง Discord และหน้าตรวจสลิป |
| `services/` | กฎรายจ่าย OCR การบันทึก และรายงาน |
| `dashboard/` | หน้า Streamlit และกราฟ |
| `database/` | Schema, migration และสคริปต์ตรวจฐานข้อมูล |
| `scripts/`, `n8n_workflows/` | งาน Windows และ workflow รายงาน |
| `tests/` | ชุดทดสอบและข้อมูลจำลอง |

**ผลที่คาดและวิธีตรวจ** `pip check` แสดง `No broken requirements found.` แล้วตรวจว่า `.\.venv\Scripts\python.exe --version` ยังเป็น Python 3.13

**เมื่อผิดพลาด** ถ้า `git clone` พบโฟลเดอร์ชื่อซ้ำ ให้เลือกโฟลเดอร์แม่ใหม่หรือใช้โฟลเดอร์เดิมหลังตรวจ `git status` ถ้า pip หาไฟล์ไม่พบ ให้ตรวจ `Get-Location` และ `Test-Path .\requirements.txt` ถ้าติดตั้งไลบรารีล้ม ให้เก็บชื่อแพ็กเกจและข้อความผิดพลาดก่อนแก้ และเก็บ `.venv` ของงานอื่นไว้

**ภาพที่ควรจับ** รายการโฟลเดอร์ใน VS Code และผล `pip check` โดยซ่อนพาธส่วนตัว

[บท 03 ตั้งค่า Discord](03-discord-bot.md) · [บท 08 เปิด Dashboard แบบออฟไลน์](08-streamlit.md)
