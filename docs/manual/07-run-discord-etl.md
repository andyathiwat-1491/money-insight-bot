# 07 รันบอทและเข้าใจกระบวนการ ETL

**เป้าหมาย** ทดลองคำสั่งและดูผลบันทึกด้วยข้อมูลจำลอง พร้อมแยกขั้นตอนตรวจ Production ที่จำเป็นต้องมีสิทธิ์

**สิ่งที่ต้องมี** บอทและเซิร์ฟเวอร์จากบท 03 และ SQLite Demo ที่สร้างตามบท 08 เปิด Terminal จากรากโปรเจกต์

```powershell
$env:SPENDING_MODE = 'demo'
$env:SPENDING_PROD_WRITES_ENABLED = 'disabled'
.\.venv\Scripts\python.exe -c "from discord_bot.bot import main; raise SystemExit(main(allow_development=True))"
```

1. เปิด Discord ในเซิร์ฟเวอร์ทดลอง พิมพ์ `/help` เลือกบอทของตัวเอง
2. ใช้ `/expense` กรอกยอดและหมวดตามฟิลด์ที่คำสั่งของโหมดนี้แสดง ใช้ยอดจำลอง กดส่งแล้วตรวจ SQLite ผ่าน Dashboard บท 08
3. ถ้าต้องการทดลอง OCR ให้ติดตั้ง Tesseract สำหรับ Windows พร้อมไฟล์ภาษา `tha` และ `eng` จากแหล่งติดตั้งที่ผู้ดูแลตรวจสอบ เปิด Terminal ใหม่แล้วรัน `tesseract --version` กับ `tesseract --list-langs` ใช้รูป PNG/JPEG จำลองผ่าน `/receipt` ขนาดไม่เกิน 5 MB ต่อรูป แล้วตรวจค่าก่อนบันทึก บอทเรียก OCR บนเครื่องเอง
4. เมื่อต้องหยุด ให้กด Ctrl+C ใน Terminal ของบอท แล้วเปิดใหม่จากโฟลเดอร์เดิมหากต้องการรันต่อ

### ETL ของโครงการบนคลาวด์

- **Extract** บอทรับค่าจากคำสั่ง หรืออ่านยอดและวันเวลาจากรูปผ่าน Tesseract
- **Transform** Python ตรวจเจ้าของ หมวด ยอด และเวลาตามกฎของระบบ ผู้ใช้ตรวจผลก่อนบันทึกสลิป
- **Load** ระบบพักเหตุการณ์ใน Atlas สถานะ `pending` แล้วเรียกฟังก์ชัน SQL ให้ลง PostgreSQL เมื่อสำเร็จได้ `transaction_id` และเปลี่ยนสถานะเป็น `committed`

ระบบใช้รหัส interaction สำหรับรายจ่าย และแฮชไฟล์ของเจ้าของสำหรับสลิปเพื่อให้การลองซ้ำไม่สร้างรายการเดิมเพิ่ม การครอปรูปอาจทำให้ค่าแฮชเปลี่ยน คิวรายจ่าย Production มีรอบ recovery จากบอทที่ทำงานอยู่ จึงไม่ควรเปิดโปรเซส recovery ซ้ำกับบอท การอ่าน `pending` จาก Atlas และเทียบรหัสกับ Supabase ใช้แยกงานที่ยังค้างจากงานที่บันทึกแล้ว

**ขอบเขตที่ตรวจสอบได้** Demo ใช้ SQLite กับข้อมูลจำลองและรองรับ OCR ในเครื่อง ระบบของกลุ่มมีทาง Production สำหรับสลิปแยกผ่าน `scripts/main_discord_local.py` และ receipt writer เฉพาะ ส่วน `discord_bot.bot` ใน Production ปิด receipt preview และ receipt writes ตามค่าตั้งต้นของ template อย่าเปิดสวิตช์การเงินเพื่อแก้ข้อผิดพลาด ข้อจำกัดการติดตั้งอิสระอยู่ในบท 05

ในระบบของกลุ่มที่ได้รับอนุญาตแล้ว คำสั่งด้านล่างตรวจสิทธิ์และ indexes แบบอ่านอย่างเดียวเมื่อค่าจำเป็นครบ

```powershell
$env:SPENDING_MODE = 'production'
$env:SPENDING_PROD_WRITES_ENABLED = 'disabled'
.\.venv\Scripts\python.exe -m services.mvp_cli preflight
```

**ผลที่คาดและวิธีตรวจ** Demo ตอบ `/help` และรายจ่ายจำลองปรากฏใน Dashboard หากกำลังตรวจระบบคลาวด์ ให้ดูผล preflight และตรวจรายการเดิมทั้งสองฐานก่อนส่งใหม่ การรันคำสั่ง `recover` เป็นการเขียน ต้องแยกสิทธิ์และหยุด worker อื่นก่อนตามคู่มือผู้ดูแล

**เมื่อผิดพลาด** เริ่มจากดูว่า Windows ยังมีโปรเซสบอท บอทอยู่ในเซิร์ฟเวอร์ถูกต้อง และโหมดที่ใช้คือ Demo ถ้า OCR อ่านไม่ได้ ให้ตรวจลิสต์ภาษา Tesseract และลองรูปทดสอบที่ชัดกว่า

**ภาพที่ควรจับ** ผล `/help`, ตัวอย่างสลิปสังเคราะห์ใน DM หรือผลตรวจคิวแบบปิดรหัส

[คู่มือ Tesseract](https://tesseract-ocr.github.io/tessdoc/Installation.html) · [คู่มือผู้ดูแล](../production_operations.md) · [ตรวจทั้งระบบ](10-end-to-end-test.md)
