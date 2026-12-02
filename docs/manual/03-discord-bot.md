# 03 สร้างบอท Discord สำหรับเดโม

**เป้าหมาย** สร้าง Discord Application ของตัวเองและยืนยันว่า `/help` ตอบในเซิร์ฟเวอร์ทดสอบ

**สิ่งที่ต้องมี** บัญชี Discord เซิร์ฟเวอร์ส่วนตัวที่คุณมีสิทธิ์ติดตั้งแอป และโปรเจกต์จากบท 02

1. เปิด **Discord Developer Portal → Applications → New Application** ตั้งชื่อแอป จากหน้า **General Information** คัดลอก **Application ID** ไว้ในบันทึกส่วนตัว
2. เปิด **Bot → Reset Token** เพื่อสร้างโทเคนสำหรับแอปใหม่ เก็บ token ไว้ใน `DISCORD_BOT_TOKEN` ใน `.env` ตามบท 06 โทเคนคือรหัสผ่านของบอท
3. เปิด **Installation** เลือก **Guild Install** และตั้ง scopes เป็น `applications.commands` กับ `bot` ใช้สิทธิ์ขั้นต่ำสำหรับห้องทดสอบ เช่น View Channels และ Send Messages หลีกเลี่ยง Administrator ใช้ลิงก์ติดตั้งที่ Portal ให้มา เลือกเซิร์ฟเวอร์ทดสอบ แล้วกด **Authorize**
4. ในแอป Discord เปิด **User Settings → Advanced → Developer Mode** คลิกขวาที่ไอคอนเซิร์ฟเวอร์แล้วเลือก **Copy Server ID** สำหรับ `DISCORD_GUILD_ID` คลิกขวาที่โปรไฟล์ผู้ทดสอบแล้ว **Copy User ID** สำหรับ `SPENDING_OWNER_DISCORD_ID` ค่าทั้งสองคนละตัวกับ Application ID
5. ตั้ง `SPENDING_MODE=demo` และสร้างฐาน SQLite ตามบท 08 โดยใช้ User ID ของผู้ทดสอบ แล้วเปิดบอทตามบท 07

```powershell
$env:SPENDING_MODE = 'demo'
.\.venv\Scripts\python.exe -c "from discord_bot.bot import main; raise SystemExit(main(allow_development=True))"
```

**ผลที่คาดและวิธีตรวจ** Terminal แจ้งซิงก์คำสั่ง guild และ DM `/receipt` จากนั้นพิมพ์ `/help` แล้วเลือกชื่อบอทของคุณในเมนูคำสั่ง บอทเดโมใช้คอนฟิกของตัวเองและไม่ต้องคัดลอก token ของ MAIN คำสั่ง `python -m discord_bot.bot` โดยปกติเข้าเส้นทาง Production

**เมื่อผิดพลาด** ตรวจ Guild ID, Bot Token, การเลือกเซิร์ฟเวอร์, scopes และสิทธิ์ห้อง ถ้ามีบอทสองตัวชื่อตรงกัน ให้ดูชื่อแอปข้าง slash command ก่อนกด ถ้า token เคยหลุด ให้ Reset Token แล้วอัปเดตเฉพาะที่เก็บส่วนตัว

**ภาพที่ควรจับ** เมนู scopes หรือผล `/help` ในเซิร์ฟเวอร์จำลอง ห้ามแคปหน้า token หรือรหัสผู้ใช้จริง

[Discord Developer Portal](https://discord.com/developers/applications) · [แนวทางตั้งค่าแอป Discord](https://docs.discord.com/developers/quick-start/getting-started) · [บท 07 รันบอทและเข้าใจ ETL](07-run-discord-etl.md)
