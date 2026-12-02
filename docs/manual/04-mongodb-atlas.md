# 04 เตรียม MongoDB Atlas

**เป้าหมาย** เตรียมฐานข้อมูลเอกสารและตรวจโครงสร้างคิวในคลัสเตอร์ทดลองของตัวเอง คิวคือที่พักเหตุการณ์ระหว่างรอให้ PostgreSQL บันทึกสำเร็จ

**สิ่งที่ต้องมี** บัญชี Atlas โครงการใหม่ที่แยกจาก MAIN และ Python environment จากบท 02 การทำบทนี้เป็นอิสระจากการเปิดบอท Production

1. ใน Atlas เลือกโครงการของตัวเอง แล้วสร้าง Cluster แบบ **Free** (เดิมเรียก M0) ถ้าหน้าจอเสนอ Flex, Dedicated, บริการเสริม หรือค่าใช้จ่าย ให้กลับไปเลือก Free
2. เข้า **Security → Database & Network Access → IP Access List → Add IP Address** ใส่ public IP ของเครื่องที่รันงานเท่านั้น ถ้า IP เปลี่ยน ให้แก้รายการแบบเจาะจง
3. เข้า **Database Users → Add New Database User** ใช้บัญชี operator เพื่อสร้าง collection และ index ในฐานทดลองแยกจากบัญชี runtime ในการกำหนด Custom Role ให้จำกัดที่ `spending_behavior.production_discord_events` และให้ actions ตามตัวตรวจ `find`, `insert`, `update`, `listIndexes` เท่านั้น สำหรับ `production_receipt_events` ใช้ runtime แยกที่มี `find`, `insert`, `update` เฉพาะ collection นี้ ถ้าบัญชีหรือแผนไม่มีเมนูหรือสิทธิ์ที่ตัวตรวจต้องการ ให้หยุดก่อนเปิด writer
4. ที่คลัสเตอร์กด **Connect → Drivers** นำ URI ของแต่ละบัญชีไปเก็บในคอนฟิกส่วนตัวตามบท 06 ใช้ hostname Atlas จาก Connect และ URL-encode อักขระพิเศษของ username/password ใน URI

กำหนด `MONGODB_PROD_HOST` เป็น hostname ของคลัสเตอร์ทดลอง, `MONGODB_PROD_OPERATOR_URI` เป็น URI ของ operator และ `MONGODB_PROD_URI` เป็น URI ของ runtime ที่แยกกัน ตัวแปรมีชื่อ PROD ตามสคริปต์ แม้คุณใช้คลัสเตอร์ทดลองของตัวเอง

```powershell
$env:SPENDING_PROD_WRITES_ENABLED = 'disabled'
.\.venv\Scripts\python.exe -m database.mongodb.verify_production_queue --create
.\.venv\Scripts\python.exe -m database.mongodb.setup_production_receipts --apply
.\.venv\Scripts\python.exe -m database.mongodb.verify_production_queue --runtime
```

**ผลที่คาดและวิธีตรวจ** สองคำสั่งแรกสร้าง metadata, validator และ indexes โดยไม่มีการเพิ่มเหตุการณ์รายจ่าย คำสั่งที่สามตรวจสิทธิ์และ indexes แบบอ่านอย่างเดียวสำหรับคิว Discord เปิด **Data Explorer → spending_behavior** แล้วตรวจชื่อ collection และแท็บ **Indexes** คิวสลิปมี unique index เจ้าของกับแฮชรูป และ TTL index ที่ลบเอกสารเมื่อหมดอายุ สคริปต์ `setup_collections.py` เป็นชุด collection ทั่วไปคนละชุด

### เตรียม Atlas สำหรับโหมด TEST ของบอท

โหมด `test` ตรวจ `spending_behavior.raw_discord_messages` และ unique index บน `discord_message_id` ใช้สคริปต์ต่อไปนี้เฉพาะคลัสเตอร์ TEST ที่ว่างและได้รับอนุญาต สคริปต์อ่าน `MONGODB_URI` ของ operator และ `MONGODB_DATABASE=spending_behavior` จากไฟล์ `.env` โดยตรง ส่วนบอทอ่าน `MONGODB_TEST_URI` ของ runtime แยกต่างหาก ให้ runtime มี `listIndexes`, `find` และ `insert` เฉพาะ `raw_discord_messages` สำหรับงานที่โค้ดใช้

```powershell
.\.venv\Scripts\python.exe -m database.mongodb.setup_collections
```

ตรวจว่าได้ข้อความ `Ready: raw_discord_messages` และ unique index จริงในแท็บ **Indexes** ก่อนทดสอบ preflight ในบท 05 สคริปต์นี้ตั้ง validator และ indexes หลาย collection จึงไม่ควรเรียกกับฐานที่มีข้อมูลเดิมโดยยังไม่ตรวจผลกระทบ

**เมื่อผิดพลาด** ตรวจ IP allowlist, ชื่อ Database User, URL encoding, DNS SRV และสิทธิ์ตาม collection ตรวจเวลาบนเครื่องและ TLS ก่อนเชื่อมใหม่ หาก validator เดิมต่างจากสคริปต์ ให้หยุดโดยไม่ลบ collection ห้ามแก้ด้วยการปิด TLS validation

**ภาพที่ควรจับ** ชื่อ collection และ Indexes ในคลัสเตอร์จำลอง โดยไม่เปิด connection string หรือเอกสารจริง

[ข้อจำกัด Atlas Free](https://www.mongodb.com/docs/atlas/reference/free-shared-limitations/) · [จัดการ Database Users](https://www.mongodb.com/docs/atlas/security-add-mongodb-users/) · [สคริปต์คิว Discord](../../database/mongodb/verify_production_queue.py) · [สคริปต์คิวใบเสร็จ](../../database/mongodb/setup_production_receipts.py)
