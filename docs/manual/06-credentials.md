# 06 จัดการรหัสและตัวแปรตั้งค่า

**เป้าหมาย** ให้โปรแกรมอ่านค่าที่ต้องใช้จากเครื่องของคุณโดยไม่ส่งรหัสผ่านเข้า Git

**สิ่งที่ต้องมี** โฟลเดอร์โครงการส่วนตัวและบัญชี Windows เดิม ให้แยกค่าของ Demo, TEST และ Production คนละชุด

### ใช้ .env บนเครื่องของตัวเอง

```powershell
if (-not (Test-Path -LiteralPath .env)) { Copy-Item -LiteralPath .env.example -Destination .env }
git check-ignore -- .env
```

เปิด `.env` จาก Explorer ใน VS Code ใส่ค่าของตัวเองแทนข้อความในเครื่องหมาย `< >` ค่าขึ้นต้นด้วย `$env:` ที่ตั้งใน PowerShell มีผลทับ `.env` เฉพาะหน้าต่างนั้นและโปรเซสลูก ตัวอย่างการตั้งโหมดโดยไม่ใส่รหัสผ่านในประวัติคำสั่ง

```powershell
$env:SPENDING_MODE = 'demo'
$env:SPENDING_PROD_WRITES_ENABLED = 'disabled'
$env:SPENDING_PROD_RECEIPT_WRITES_ENABLED = '0'
$env:SPENDING_TEST_WRITES = 'disabled'
```

| ค่าที่พบ | ใส่อะไรและใช้ที่ไหน |
|---|---|
| `DISCORD_BOT_TOKEN` | โทเคนบอท Demo จาก Developer Portal |
| `DISCORD_GUILD_ID`, `SPENDING_OWNER_DISCORD_ID` | เลขเซิร์ฟเวอร์และผู้ทดสอบของตัวเอง |
| `SUPABASE_TEST_*`, `MONGODB_TEST_URI` | ค่าจากระบบทดสอบเท่านั้น ตรวจตามบท 04–05 |
| `SUPABASE_PROD_PUBLISHABLE_KEY` | คีย์สำหรับ API ฝั่งผู้ใช้ ใช้คู่กับ Supabase Auth และ RLS |
| Runtime password, bot token, webhook | ความลับฝั่งเซิร์ฟเวอร์ เก็บเฉพาะโปรเซสหรือ vault ที่ต้องใช้ |
| `SPENDING_SUMMARY_TOKEN` | รหัสเฉพาะของ summary server ใช้ตัวอักษร URL-safe อย่างน้อย 32 ตัว |

### ใช้ Windows DPAPI เมื่อสคริปต์รองรับ

DPAPI เข้ารหัสค่ากับบัญชี Windows ปัจจุบัน ตัวอย่างต่อไปนี้สร้างไฟล์ทดสอบใน `LocalAppData` เพื่ออธิบายการทำงาน ในงานจริงใช้ชื่อไฟล์และโฟลเดอร์ที่สคริปต์ตรงเส้นทางกำหนด

```powershell
$vault = Join-Path $env:LOCALAPPDATA 'MoneyInsightManual\DemoVault'
New-Item -ItemType Directory -Path $vault -Force | Out-Null
$value = Read-Host 'Enter a test secret' -AsSecureString
try {
    $value | ConvertFrom-SecureString | Set-Content -LiteralPath (Join-Path $vault 'DEMO_ONLY.dpapi')
} finally {
    $value.Dispose()
}
```

ใช้ **File Explorer → Properties → Security** ตรวจสิทธิ์ของโฟลเดอร์ส่วนตัว ให้ task รันด้วยบัญชี Windows เดียวกับผู้สร้างไฟล์ อย่าย้าย blob ไปอีกบัญชีแล้วคาดว่าจะเปิดได้ การหมุนโทเคนให้สร้างตัวใหม่ในบริการต้นทาง อัปเดต vault ที่สคริปต์อ่าน ปิดโปรเซสเดิม และทดสอบปลายทางก่อนถอนตัวเก่าเมื่อบริการรองรับ

**ผลที่คาดและวิธีตรวจ** `git check-ignore -- .env` แสดง `.env` ไฟล์ DPAPI อยู่ภายนอก repo ตรวจด้วย `Test-Path` โดยไม่เปิดค่าหรือถอดรหัสลง Terminal

**เมื่อผิดพลาด** ถ้าค่าไม่เปลี่ยน ให้เช็กว่าตัวแปรของโปรเซสยังทับไฟล์อยู่หรือไม่ ถ้า DPAPI เปิดไม่ได้ ใช้บัญชี Windows เดิม หรือให้ผู้ดูแลสร้างไฟล์ใหม่ อย่าคัดค่าลง issue, screenshot, chat หรือ workflow export

**ภาพที่ควรจับ** ชื่อไฟล์ `.env.example` หรือผล git ignore เท่านั้น

[แบบฟอร์มตัวแปร](../../.env.example) · [การตั้งบอท](03-discord-bot.md) · [งานผู้ดูแลระดับสูง](../production_operations.md)
