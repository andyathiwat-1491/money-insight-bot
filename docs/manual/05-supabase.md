# 05 เตรียม Supabase PostgreSQL และตรวจความเป็นเจ้าของ

**เป้าหมาย** สร้างฐานข้อมูล TEST ของตัวเองและเข้าใจข้อจำกัดระหว่างการสร้าง schema กับการต่อบอท Production

**สิ่งที่ต้องมี** องค์กร Supabase บน Free Plan และโปรเจกต์ทดลองที่แยกจากกลุ่ม ผู้ดูแลต้องมีสิทธิ์สร้างแอป schema และ role ที่ migration ระบุ ห้ามรันกับโปรเจกต์ที่มีข้อมูลจริงโดยใช้คู่มือนี้

### สร้างโครงการทดลองและตรวจสิทธิ์

1. เปิด Supabase Dashboard แล้วกด **New project** เลือก Organization ที่แสดงแผน Free ใส่ชื่อ TEST และตั้งรหัสผ่าน PostgreSQL ในตัวจัดการรหัสผ่าน ถ้ามีการขออัปเกรดให้หยุดตรวจแผนก่อน
2. เปิด **SQL Editor → New query** แล้วรันคำสั่งตรวจเวอร์ชันแบบอ่านอย่างเดียว

```sql
SELECT current_setting('server_version_num') AS version, current_user;
```

3. ใช้บัญชีผู้ดูแลของโปรเจกต์ TEST และตรวจให้แน่ใจว่า schema ของแอปยังว่าง ให้คัดลอก SQL ทีละไฟล์ไปยัง **SQL Editor** แล้วกด **Run** ทีละชุดตามตาราง หยุดที่ข้อผิดพลาดแรก ไฟล์มี transaction ของตัวเอง
4. สำหรับการเชื่อมต่อจาก Python ให้เปิด **Connect** และจด hostname, port และชื่อผู้ใช้ของ **Direct connection** หรือ **Session pooler** ตามเอกสาร TEST เก็บใบรับรอง CA ที่ตรวจสอบแล้ว และใช้ `sslmode=verify-full` บัญชี PostgreSQL แยกจากอีเมล Supabase Auth

| ลำดับ | ไฟล์ | หน้าที่ |
|---|---|---|
| 01 | [01_schema.sql](../../database/supabase/01_schema.sql) | สร้างตารางของแอปและ schema ส่วนตัว |
| 02 | [02_row_level_security.sql](../../database/supabase/02_row_level_security.sql) | จำกัดการอ่านแต่ละแถวตามเจ้าของ หรือ RLS |
| 03 | [03_discord_slash_expense.sql](../../database/supabase/migrations/03_discord_slash_expense.sql) | สร้างฟังก์ชันรับรายจ่ายจาก Discord และ role จำกัดสิทธิ์ |
| 04 | [04_production_discord_replay.sql](../../database/supabase/migrations/04_production_discord_replay.sql) | เพิ่มบัญชีแยกการประมวลผลซ้ำของเส้นทาง Production |
| 05 | [05_production_receipt_writer.sql](../../database/supabase/migrations/05_production_receipt_writer.sql) | สร้าง writer และตารางกันสลิปซ้ำ |
| 06 | [06_fix_receipt_replay_conflict_target.sql](../../database/supabase/migrations/06_fix_receipt_replay_conflict_target.sql) | แก้ conflict target ของ writer สลิป |
| 07 | [07_enable_dated_discord_expenses.sql](../../database/supabase/migrations/07_enable_dated_discord_expenses.sql) | แยกวันที่รายการย้อนหลังจากเวลาของคำสั่ง Discord |

เส้นทาง TEST ของ `services/supabase_test.py` ใช้การตั้งค่า TEST และ migration ถึง 03 ตาม [ขั้นตอน deploy TEST](../supabase_test_deployment.md) ส่วน 04–07 เป็นเส้นทาง Production ของโครงการ ต้องทบทวนสิทธิ์ managed PostgreSQL และแยกการทดสอบก่อนใช้ migration แต่ละขั้น Role membership ของ 03 ขึ้นไปต้องการ PostgreSQL 16+ ส่วน Production preflight ของ Python ตรวจเฉพาะ major 17

### สร้างผู้ใช้และตรวจการแยกข้อมูล

ใน **Authentication → Users → Add user** สร้างบัญชีสังเคราะห์สองบัญชี ใน **Table Editor** ตรวจ `public.users` ว่า `id` ตรงกับ UUID จาก Auth ผูก `discord_user_id` กับผู้ทดสอบที่อนุญาต ใช้ [ไฟล์เชื่อม owner สำหรับ TEST](../../database/supabase/link_discord_test_owner.sql) โดยกรอกค่าของ TEST ตามคำแนะนำในไฟล์และทบทวนก่อน Run คาดว่าจะได้ `Linked` หรือ `Already linked` ไฟล์นี้สร้างโปรไฟล์ที่ผูกกับ Discord เท่านั้น ให้สร้างหมวดทดลองแยกใน **Table Editor → categories → Insert** โดยใส่ `user_id` เป็น UUID ของเจ้าของและ `name` เป็นชื่อหมวดจำลอง ผู้ดูแลใช้บัญชี operator ทำงานครั้งเดียว ส่วนบอทใช้เฉพาะ login ที่ได้รับสิทธิ์เรียกฟังก์ชันตามบท provision ในเอกสาร TEST

หลังตั้งค่า `SUPABASE_TEST_*`, `SPENDING_OWNER_DISCORD_ID` และ `MONGODB_TEST_URI` ตามบท 04 และ `.env.example` แล้ว ตรวจจาก PowerShell ค่า `DISCORD_TEST_APPLICATION_ID` ต้องตรงกับแอปทดสอบเมื่อต้องการใช้เส้นทางบันทึกที่ได้รับอนุมัติ

```powershell
$env:SPENDING_MODE = 'test'
$env:SPENDING_TEST_WRITES = 'disabled'
.\.venv\Scripts\python.exe -m services.mvp_cli preflight
```

**ผลที่คาดและวิธีตรวจ** บัญชี A อ่านข้อมูลของตนเองได้ ส่วนบัญชี B ใช้เซสชัน Auth คนละชุดและต้องไม่เห็นแถวของ A การเห็นข้อมูลผ่าน Table Editor ขณะเป็น `postgres` ไม่ใช่หลักฐาน RLS ให้ใช้การตรวจ [RLS สำหรับ TEST](../../tests/database/test_rls.sql) เฉพาะฐานทดลองที่ผู้ดูแลอนุญาต

**BLOCKED สำหรับ Production ใหม่จาก clone** `ProductionReader` ล็อก project ref และ API URL ของกลุ่ม ส่วน `ProductionStore` ล็อก pooler และตรวจ PostgreSQL 17 การเปลี่ยน `.env` ให้ชี้โครงการใหม่จึงยังไม่ทำให้ Production รองรับโครงการอิสระ แม้มี SQL ครบ การเปิดใช้งานกับโครงการอื่นต้องปรับการกำหนด target และทดสอบชุด role, owner binding และใบรับรองอีกครั้ง

**เมื่อผิดพลาด** ตรวจโครงการในแถบชื่อ, project ref, hostname, username suffix ของ pooler และใบรับรอง หยุดเมื่อเจอ `permission denied`, เวอร์ชันต่ำ หรือ schema มีอยู่ครึ่งหนึ่ง เก็บข้อความที่ปิดข้อมูลลับไว้ตรวจ แล้วทบทวนสิทธิ์ตามคู่มือ TEST

**ภาพที่ควรจับ** SQL Editor ที่แสดงผลเวอร์ชัน หรือ Table Editor ที่ใช้ข้อมูลสังเคราะห์และปิด UUID

[Supabase Free Plan](https://supabase.com/docs/guides/platform/billing-on-supabase) · [วิธีเชื่อมต่อ PostgreSQL](https://supabase.com/docs/guides/database/connecting-to-postgres) · [การจัดการผู้ใช้ Auth](https://supabase.com/docs/guides/auth/users) · [คู่มือผู้ดูแลระบบกลุ่ม](../production_operations.md)
