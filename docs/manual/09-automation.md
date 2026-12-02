# 09 ตั้งเวลารายงานและตรวจการส่ง

**เป้าหมาย** เข้าใจสองเส้นทางที่มีจริง ตรวจตารางเวลาและหยุดงานได้โดยไม่ส่งรายงานซ้ำ

**สิ่งที่ต้องมี** บัญชีและปลายทางทดสอบของตัวเองที่ได้รับอนุญาต สำหรับงานของกลุ่มต้องมีอีเมล Supabase Auth, Discord recipient ที่ตรวจ binding แล้ว และ vault DPAPI ของบัญชี Windows เดียวกับงาน

| เส้นทาง | ใครตั้งเวลา | ผลลัพธ์ |
|---|---|---|
| TEST ของกลุ่ม | Windows Task Scheduler วันที่ 1 ของทุกเดือน 09:00 ตามเวลาไทย | รายงานสรุปแบบข้อความไปยัง Discord DM ของ TEST |
| MAIN ของกลุ่ม | Schedule Trigger ใน n8n วันที่ 1 เวลา 09:00 เขตเวลา `Asia/Bangkok` โดย Windows เปิด n8n ตอนเข้าสู่ระบบ | PDF ของเดือนก่อนหน้าไปที่ช่องส่วนตัว `#monthly-spending-report` |
| Demo ติดตั้งใหม่ | ผู้ใช้รันเอง | ทดลองสร้าง PDF จาก SQLite จำลอง ไม่ต้องมี n8n |

ดังนั้น **n8n ไม่จำเป็นต่อ Demo หรือเส้นทาง Task Scheduler ของ TEST** แต่ **มีการใช้ n8n สำหรับรายงาน PDF ของ MAIN** และมี workflow ใน GitHub แล้ว

### ตรวจงาน TEST ด้วย Task Scheduler

1. ผู้ดูแลเส้นทางที่ได้รับอนุญาตเตรียมไฟล์ DPAPI ตามชื่อกำหนดใน `scripts/Invoke-ProductionDailyReport.ps1` ตามบท 06 ตรวจ fingerprint บัญชี TEST, target และ recipient ก่อนส่งจริง ให้บัญชี Windows เดิมเป็นเจ้าของไฟล์และเป็นบัญชีรันงาน
2. ตรวจ **Settings → Time & language → Date & time** ให้ Windows ใช้เวลาไทย รันคำสั่งแรกเพื่อดูผล เวลาไทยต้องแสดง `SE Asia Standard Time`
3. ใช้คำสั่ง preview แบบอ่านอย่างเดียวกับ vault ของตนเอง งานลงทะเบียนด้านล่างเป็นขั้นตอนสำหรับผู้ดูแลระบบเดิมเมื่อผ่าน preview และได้รับอนุญาตให้ส่งอัตโนมัติแล้วเท่านั้น สคริปต์ลงทะเบียนจะตรวจไฟล์ DPAPI ที่ vault `TestReport` และค่า `SPENDING_PROD_REPORT_SCHEDULE_ENABLED`

```powershell
Get-TimeZone
$vault = Join-Path $env:LOCALAPPDATA 'MoneyInsightRecovery\TestReport'
& .\scripts\Invoke-ProductionDailyReport.ps1 -SecretDirectory $vault -PreviewDate 2026-11-30
# ผู้ดูแล TEST ที่ได้รับอนุญาตแล้วเท่านั้น
& .\scripts\Register-ProductionMonthlyTestReport.ps1
```

4. เปิด **Win+R → taskschd.msc → Task Scheduler Library → Money Insight TEST Monthly Discord Report → Triggers** ตรวจวันที่ 1 เวลา 09:00 และใช้ **Next Run Time** / **Last Run Result** ประกอบ Pause/Resume ด้วยคลิกขวา **Disable / Enable** ที่งานนี้เฉพาะเมื่อได้รับสิทธิ์ หากกด Run นอกตาราง ตัวสคริปต์อาจข้ามตามเงื่อนไขเวลา

### ตรวจ n8n ของ MAIN

ผู้ดูแลระบบเดิมใช้ [workflow อัตโนมัติ](../../n8n_workflows/main_monthly_pdf_automatic.json) กับตัวรับคำขอบนเครื่องใน [สคริปต์ Python](../../scripts/try_main_monthly_n8n_local.py) และ [ตัวลงทะเบียน Windows](../../scripts/Register-MainN8nMonthlyReport.ps1) ตรวจใน n8n ที่ **Overview → Money Insight - MAIN monthly PDF automatic → Published → Monthly at 09:00 Bangkok** ค่า cron คือ `0 0 9 1 * *` ส่วน [workflow สั่งเอง](../../n8n_workflows/main_monthly_pdf_trial.json) ใช้ **Select report month (YYYY-MM) → Execute workflow** เดือนปัจจุบันได้ PDF แบบ Month-to-date

**BLOCKED สำหรับ clone ใหม่** เครื่องต้องมี Node.js สำหรับ Windows และ n8n ในพาธ runtime ที่ตัวเรียกงานคาดไว้, MAIN binding กับคีย์ Supabase ที่ตรงกับโครงการที่ล็อกไว้, webhook ที่ผ่านการตรวจ และไฟล์รหัสช่องส่วนตัวจากผู้ดูแล ส่วนปลายทางไม่ถูกบรรจุในไฟล์ workflow การ import JSON อย่างเดียวจึงยังส่ง PDF ไม่ได้

**ผลที่คาดและวิธีตรวจ** TEST ใช้ log และรายการใน DM ส่วน MAIN ใช้ Executions ของ n8n และการยืนยันไฟล์ในช่องส่วนตัว ระบบบันทึก reservation แยกตามงวด ดูสถานะก่อนกดใหม่หากเครือข่ายหลุด การตั้ง trigger และผลทดสอบแบบ Manual ยืนยันว่าตั้งค่าได้ ส่วนรอบจริงต้องดูหลักฐานหลังเวลาส่ง

**เมื่อผิดพลาด** ตรวจว่าเครื่องเปิด ไม่ Sleep มีอินเทอร์เน็ต และบัญชี Windows ที่รันงานเป็นเจ้าของ DPAPI หากกำลังดูแล n8n การ Unpublish เฉพาะ workflow อัตโนมัติหยุดรอบส่งในเซสชันปัจจุบัน ตัวเปิดอัตโนมัติจะ Publish workflow กลับเมื่อเริ่มโปรเซสใหม่ ถ้าต้องหยุดข้ามการรีสตาร์ต ให้ Disable งานเปิด n8n ของ MAIN ใน Windows และเลือก End หากงานยัง Running เมื่อพร้อมให้ Enable และ Run งานเดิม แล้วตรวจสถานะ Published และเก็บ ledger ไว้เพื่อกันการส่งซ้ำ

**ภาพที่ควรจับ** แท็บ Triggers ของ TEST หรือโหนด Schedule Trigger ของ n8n พร้อม timezone โดยปิดทับค่าความลับ

[Schedule Trigger ของ n8n](https://docs.n8n.io/integrations/builtin/core-nodes/n8n-nodes-base.scheduletrigger/) · [คู่มือผู้ดูแลระบบกลุ่ม](../production_operations.md)
