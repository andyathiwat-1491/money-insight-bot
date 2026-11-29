# คู่มือสาธิต Money Insight Bot วันที่ 28 พฤศจิกายน 2026

ใช้บัญชี Discord เจ้าของที่ตั้งไว้และใบเสร็จจำลองเท่านั้น จัดรูป PNG/JPEG ที่ต่างกัน 10 รูปไว้ล่วงหน้า แต่ละรูปไม่เกิน 5 MiB และ 12 ล้านพิกเซล เก็บรูปไว้นอก Git สำหรับการสาธิต `/summary` ให้ใช้วันที่ 28 พฤศจิกายน 2026 เวลาใดเวลาหนึ่งตามกรุงเทพฯ หากซ้อมวันอื่น ให้แก้วันที่ในใบเสร็จเป็นวันซ้อมก่อนกดยืนยัน

## 1. เปิดโปรเจกต์และเตรียมฐานข้อมูล

เปิด Windows PowerShell แล้วรัน

```powershell
Set-Location -LiteralPath 'C:\Users\YOUR_USER\Desktop\Year 1 sem2\DADS5001_Aj.Thitirat_Aj.Ekarat_SUN\AI-Spending-Behavior-Assistant'
code --reuse-window .
```

ตรวจในเครื่องว่า `.env` มีค่า `DISCORD_BOT_TOKEN`, `DISCORD_GUILD_ID`, `SPENDING_OWNER_DISCORD_ID` และ `SPENDING_SUMMARY_TOKEN` ที่ใช้งานได้ ตั้ง token รายงานเป็นอักขระ A–Z, a–z, 0–9, ขีดกลาง หรือขีดล่าง อย่างน้อย 32 ตัว เก็บหน้าต่างที่แสดงค่าเหล่านี้ไว้นอกจอที่แชร์

รันชุดนี้ใน **ทุกเทอร์มินัลสำหรับเดโม** ตั้งแต่รูทโปรเจกต์ ให้เปิดเทอร์มินัลแยกสำหรับบอต แดชบอร์ด และเซิร์ฟเวอร์รายงาน

```powershell
$env:SPENDING_MODE = 'demo'
$env:SPENDING_DEMO_DB = Join-Path $PWD.Path '.live-demo\university-2026-11-28.sqlite3'
$env:SPENDING_DEMO_RESET_ALLOWED = '0'
$env:SPENDING_TEST_WRITES = 'disabled'
```

ในเทอร์มินัลแรก รันคำสั่งเตรียมไฟล์ ฐานข้อมูลนี้ถูกสร้างไว้แล้วสำหรับเครื่องนี้ คำสั่งตรวจซ้ำได้และจะเก็บรายการเดิมไว้

```powershell
& .\.venv\Scripts\python.exe -m services.demo init
& .\.venv\Scripts\python.exe -c "import discord, streamlit; print(discord.__version__, streamlit.__version__)"
$tesseract = Get-Command tesseract.exe -ErrorAction SilentlyContinue
if ($tesseract) { & $tesseract.Source --list-langs } else { & (Join-Path $env:ProgramFiles 'Tesseract-OCR\tesseract.exe') --list-langs }
```

ผล OCR ต้องมีภาษา `tha` และ `eng` ฐานข้อมูลร่วมของทั้งสามโปรแกรมอยู่ที่

```text
C:\Users\YOUR_USER\Desktop\Year 1 sem2\DADS5001_Aj.Thitirat_Aj.Ekarat_SUN\AI-Spending-Behavior-Assistant\.live-demo\university-2026-11-28.sqlite3
```

ปุ่มรีเซ็ตใช้ได้กับไฟล์ทดสอบที่ `services.demo init` สร้างและตรวจสอบเจ้าของจาก `SPENDING_OWNER_DISCORD_ID` เท่านั้น หาก Windows ปฏิเสธการเขียนในโฟลเดอร์โปรเจกต์ ให้ใช้พาธต่อไปนี้แทนในทั้งสามเทอร์มินัล แล้วรัน `services.demo init` อีกครั้ง คำสั่งนี้สร้างไฟล์ทดสอบแยกโดยไม่เปลี่ยนสิทธิ์ Windows

```powershell
$env:SPENDING_DEMO_DB = Join-Path $env:LOCALAPPDATA 'MoneyInsightBot\Presentation\university-2026-11-28.sqlite3'
& .\.venv\Scripts\python.exe -m services.demo init
```

## 2. เปิดบริการ

หลังตั้งตัวแปรในแต่ละเทอร์มินัลตามข้อ 1 ให้รันคำสั่งของบริการนั้น

**เทอร์มินัล Bot**

```powershell
& .\.venv\Scripts\python.exe -m discord_bot.bot
```

รอข้อความ `Development guild commands synchronized.` และ `DM /receipt command synchronized.`

**เทอร์มินัล Dashboard**

```powershell
$env:SPENDING_DEMO_RESET_ALLOWED = '1'
& .\.venv\Scripts\python.exe -m streamlit run dashboard/app.py --server.address 127.0.0.1 --server.port 8501
```

เปิด `http://127.0.0.1:8501` และตรวจทั้งพาธกับ Demo ID ใน **Demo Controls** ปุ่มรีเซ็ตมีไว้สำหรับผู้ควบคุมเครื่องที่เข้าผ่าน loopback ให้คงการเชื่อมต่อไว้ในเครื่องตลอดเดโม

**เทอร์มินัล Summary Server**

```powershell
& .\.venv\Scripts\python.exe -m services.summary_server --host 127.0.0.1 --port 8765
```

รอ `SQLite summary ready on 127.0.0.1:8765.` เซิร์ฟเวอร์เดโมให้ดูรายงานแบบอ่านอย่างเดียวและปิดเส้นทาง `POST` สำหรับการจองส่งและการยืนยันส่งทั้งหมด

**n8n Docker ที่มีอยู่**

เปิด Docker Desktop และใช้ชื่อคอนเทนเนอร์จริงจากรายการ เครื่องที่ใช้ทดสอบโค้ดไม่พบ Docker CLI จึงยังต้องตรวจชื่อ พอร์ต และการเชื่อมต่อบนเครื่องที่จะเปิด n8n จริง

```powershell
docker ps -a --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.Ports}}'
$demoN8n = Read-Host 'Existing n8n container name'
docker inspect --format '{{.Name}} {{.State.Status}}' $demoN8n
docker start $demoN8n
docker port $demoN8n 5678/tcp
```

ใช้ `docker start` เฉพาะคอนเทนเนอร์ที่ผู้ดูแลยืนยันแล้วว่าไม่มี workflow ส่งรายงานที่เปิดใช้งาน หากยืนยันไม่ได้ ให้ข้าม n8n และใช้ PDF ในเครื่องตามข้อ 4 เปิด UI ที่พอร์ตที่คำสั่ง `docker port` แสดง พอร์ตมาตรฐานคือ `http://127.0.0.1:5678` เมื่อมีการแมปพอร์ตนั้น

## 3. ลำดับสาธิตใน Discord และแดชบอร์ด

1. เปิด DM ตัวต่อตัวกับบอตจากบัญชีเจ้าของ ส่งหนึ่งรูปโดยเว้นข้อความได้ หลัง OCR ตรวจยอด วัน/เวลากรุงเทพฯ และผู้รับ กด **แก้ไขข้อมูล** หากจำเป็น แล้วเลือกหนึ่งใน 10 หมวด ขณะนี้ยอดยังไม่เพิ่ม กด **ยืนยันรายจ่าย** เพื่อบันทึก
2. ส่งรูปใหม่สองรูปใน DM เดียว ยืนยันใบแรกและกด **ข้ามใบเสร็จนี้** ที่ใบสอง ตรวจสรุปจำนวนบันทึกแล้วและข้าม
3. ส่งรูปที่ยืนยันแล้วอีกครั้ง ควรขึ้น **รูปซ้ำ** ถ้าส่งไฟล์เดียวกันสองครั้งในชุดเดียว ระบบจะเปิดตรวจเพียงใบแรก ส่วนไฟล์ผิดชนิดหรือ OCR ล้มเหลวจะปรากฏในจำนวน **อ่านหรือบันทึกไม่สำเร็จ**
4. ทดลองส่ง 10 รูปที่ต่างกันใน DM เดียวหลังรีเซ็ต หรือใช้รูปใหม่ทั้งหมด รอ OCR แล้วตรวจลำดับใบ ยืนยันหรือข้ามทีละใบตามต้องการ ใช้ **ยกเลิกชุดนี้** เพื่อจบทั้งชุด ช่องทางเสริมในตัวทดสอบคือ `/receipt` โดยเว้นช่อง `image` แล้วเลือก 1–10 รูป หรือ `/receipt image:...` สำหรับรูปเดียว
5. ในเซิร์ฟเวอร์ทดสอบ ใช้ `/expense amount:65.00 category:ค่าอาหาร description:รายการจำลอง` และรัน `/summary` เพื่อเทียบยอดของวันปัจจุบันตามกรุงเทพฯ
6. ที่แดชบอร์ด เลือก **Year 2026**, **Month November** และช่วงวันที่ครอบคลุมใบเสร็จ ตรวจยอดรวม จำนวนรายการ ค่าเฉลี่ยต่อวัน หมวดที่ใช้จ่ายสูงสุด กราฟแท่งตามหมวด และกราฟแนวโน้มรายวัน ลองเปลี่ยนช่วงวันที่หรือหมวดเพื่อดูผล ช่วง 1–2 วันแสดงแนวโน้มเป็นแท่ง ช่วงยาวเป็นเส้น และวันที่ไม่มีรายการมียอดศูนย์

## 4. เปิด PDF เดือนพฤศจิกายน 2026

ในเทอร์มินัลใหม่ที่รูทและใช้ค่าข้อ 1 รันคำสั่งนี้หลังเปิด Summary Server แล้ว คำสั่งอ่าน token จากค่าท้องถิ่นและบันทึก PDF ไว้ในโฟลเดอร์เดโม

```powershell
@'
from pathlib import Path
from urllib.request import Request, urlopen
from services.mvp import config

settings = config()
request = Request(
    "http://127.0.0.1:8765/demo/monthly.pdf?month=2026-11",
    headers={"Authorization": "Bearer " + settings["SPENDING_SUMMARY_TOKEN"]},
)
target = Path(settings["SPENDING_DEMO_DB"]).parent / "money-insight-monthly-2026-11.pdf"
with urlopen(request, timeout=15) as response:
    target.write_bytes(response.read())
'@ | & .\.venv\Scripts\python.exe -
if ($LASTEXITCODE -eq 0) { Start-Process (Join-Path $PWD.Path '.live-demo\money-insight-monthly-2026-11.pdf') }
```

ตรวจยอดรวมใน PDF และตารางรายวันตามเดือนพฤศจิกายน ส่วน `GET /summary/monthly.pdf` ใช้เดือนปฏิทินก่อนหน้าตามกรุงเทพฯ สำหรับการรายงานปกติ

## 5. สาธิต n8n แบบอ่านอย่างเดียว

1. ใน n8n สร้าง workflow ชั่วคราวที่ยังไม่เผยแพร่ เพิ่ม **HTTP Request** เพียงโหนดเดียว ตั้ง Method เป็น **GET** และ URL เป็น `http://host.docker.internal:8765/summary` ใช้ credential แบบ **Header Auth** ที่ตรงกับ Summary Server เก็บค่า Bearer ไว้ใน credential และซ่อนหน้าตั้งค่าจากจอที่แชร์
2. กด **Execute step** ที่โหนด GET แล้วดู `summary` ในผล JSON ถ้าต้องการ PDF ใช้ GET `http://host.docker.internal:8765/demo/monthly.pdf?month=2026-11` ตั้ง Response Format เป็น **File** และ Output Field เป็น `data`
3. ใช้เฉพาะโหนดอ่านนี้ระหว่างเดโม ปุ่ม manual trigger ของ workflow daily ที่มีอยู่เชื่อมต่อไปยังขั้นส่ง Discord และ Schedule Trigger เชื่อมกับขั้นจองส่ง ให้ปล่อย workflow เหล่านั้นไว้ตามสถานะเดิม

## 6. รีเซ็ตและสาธิตรอบต่อไป

1. บน Dashboard ตรวจพาธและ Demo ID ใน **Demo Controls** เว้นช่วงจากการกด `/expense` หรือการส่งชุดใหม่ขณะรีเซ็ต
2. คลิก **Reset Demo Data** พิมพ์ `RESET DEMO` ในหน้าต่างยืนยัน แล้วคลิก **Confirm reset**
3. รอข้อความสำเร็จและตรวจยอดรวมกับจำนวนรายการเป็นศูนย์ ระบบล้างรายจ่าย เหตุการณ์กันบันทึกซ้ำ และแฮชใบเสร็จจากไฟล์เดโมในธุรกรรมเดียว พร้อมบันทึกเวลาและจำนวนรายการที่ล้างไว้ในตาราง `live_demo_resets` หากมีข้อผิดพลาด ให้แก้สาเหตุก่อนเปิดหน้าต่างยืนยันใหม่
4. หน้าตรวจใบเสร็จที่เปิดก่อนรีเซ็ตจะถูกปฏิเสธเมื่อกดยืนยัน ส่งไฟล์เดิมเป็น **ข้อความ DM ใหม่** หรือเริ่ม `/receipt` ใหม่ แล้วกดยืนยันแต่ละใบตามปกติ บอต แดชบอร์ด และ Summary Server ใช้งานต่อได้โดยไม่ต้องรีสตาร์ต

## 7. ปิดเดโมและคืนค่าปกติ

1. จบการตรวจที่ค้าง ปิดแท็บ Dashboard/PDF และกด **Ctrl+C** ทีละหน้าต่างในเทอร์มินัล Discord Bot, Streamlit และ Summary Server
2. ถ้าคอนเทนเนอร์ n8n ถูกเปิดขึ้นสำหรับเดโมโดยเฉพาะ ให้หยุดในเทอร์มินัลที่ตั้ง `$demoN8n` ไว้

   ```powershell
   docker stop $demoN8n
   ```

3. ปิดเทอร์มินัลเดโมทั้งหมดเพื่อทิ้งค่าตัวแปรเฉพาะเซสชัน หากต้องใช้เทอร์มินัลเดิม ให้คืนค่าด้วยคำสั่งต่อไปนี้ในเทอร์มินัลที่ใช้ชุดคำสั่งเดโม โดยปกติเปิดเทอร์มินัลใหม่แล้วใช้ค่าตาม `.env` เดิมได้เลย

   ```powershell
   Remove-Item Env:SPENDING_MODE,Env:SPENDING_DEMO_DB,Env:SPENDING_DEMO_RESET_ALLOWED,Env:SPENDING_TEST_WRITES -ErrorAction SilentlyContinue
   ```

4. คงไฟล์เดโมและประวัติรีเซ็ตไว้ในตำแหน่งที่เลือก สำหรับการใช้งานปกติ เปิดเทอร์มินัลใหม่แล้วใช้ `.env` เดิม หากต้องการระบุไฟล์หลักที่ใช้อยู่บนเครื่องนี้ ให้ตั้งค่าด้านล่างในทั้งสามเทอร์มินัลแล้วรันคำสั่งเริ่มบริการตามข้อ 2 ปุ่มรีเซ็ตจะปิดสำหรับฐานข้อมูลหลัก

   ```powershell
   $env:SPENDING_MODE = 'demo'
   $env:SPENDING_DEMO_DB = Join-Path $PWD.Path '.spending-demo.sqlite3'
   $env:SPENDING_DEMO_RESET_ALLOWED = '0'
   ```

## แก้ปัญหาหน้างาน

| อาการ | วิธีตรวจและแก้ |
|---|---|
| บอตออฟไลน์ | เปิดเทอร์มินัล Bot ค้างไว้ ตรวจข้อความตอนเริ่มว่าผ่านการยืนยันบัญชีและซิงก์คำสั่ง ตรวจอินเทอร์เน็ตและชื่อเซิร์ฟเวอร์ทดสอบ เปิดบอตเพียงหนึ่งโปรเซส |
| Discord ขึ้น Application did not respond | ตรวจว่าบอตยังทำงานและคำสั่งซิงก์แล้ว ถ้าเป็นปุ่มเก่าที่หมดเวลา หรือบอตเพิ่งรีสตาร์ต ให้เริ่มส่งชุดใหม่ ถ้ากำลังอ่านอีกชุด ให้รอจนเสร็จแล้วส่งข้อความใหม่ |
| ขึ้นรูปซ้ำ | รูปอาจบันทึกไปแล้ว อยู่ระหว่างตรวจ หรือถูกแนบซ้ำในชุดเดียว สำหรับรอบใหม่ ตรวจให้แน่ใจว่ารีเซ็ตไฟล์เดโมถูกตัวแล้ว และส่งรูปในข้อความใหม่ |
| ฐานข้อมูลผิด | เทียบพาธใน Demo Controls กับพาธที่ `services.demo init` รายงาน ตรวจ `SPENDING_MODE`, `SPENDING_DEMO_DB` และบัญชีเจ้าของในแต่ละเทอร์มินัล หากแก้ตัวแปรแล้วให้เปิดบริการนั้นใหม่ |
| Dashboard ไม่อัปเดต | รีเฟรชหน้า ตรวจว่ากดยืนยันแล้ว ตรวจปี เดือน ช่วงวันที่ หมวด และพาธฐานข้อมูล ถ้าปุ่มรีเซ็ตปิด ให้ตรวจว่าเฉพาะเทอร์มินัล Streamlit เปิด `SPENDING_DEMO_RESET_ALLOWED=1` และ bind ที่ 127.0.0.1 |
| พอร์ต 8501 หรือ 8765 ถูกใช้ | ใช้ `Get-NetTCPConnection -State Listen -LocalPort 8501,8765 -ErrorAction SilentlyContinue` หา PID แล้วตรวจว่าเป็นโปรเซสใด หยุดเฉพาะบริการเดโมเดิมจากเทอร์มินัลของมัน หรือเลือกพอร์ตอื่นและแก้ URL ของบริการนั้นให้ตรง |
| HTTP 401 | ตรวจ credential แบบ Header Auth และรูปแบบ `Authorization: Bearer …` ให้ตรงกับค่า Summary Server ในเครื่อง |
| HTTP 404 | ตรวจพาธและวิธี HTTP ให้ตรง `GET /demo/monthly.pdf?month=2026-11` เปิดเฉพาะ Summary Server เดโม เส้นทางส่งแบบ `POST` ถูกปิดในการสาธิต |
| HTTP 409 | endpoint PDF ปกติจะคืน 409 เมื่อเดือนในคำขอไม่ตรงกับเดือนก่อนหน้าตามกรุงเทพฯ ใช้พาธ `/demo/monthly.pdf` สำหรับเดือนที่เลือก ถ้าพบ 409 จากขั้น acknowledge ให้หยุด workflow นั้นในการสาธิต |
| n8n หรือ Docker ไม่ทำงาน | เปิด Docker Desktop และตรวจ `docker ps -a` กับ `docker port` ถ้า GET จากคอนเทนเนอร์เชื่อมไม่ได้ ตรวจ listener พอร์ต 8765 และ URL `host.docker.internal` หากยังติดข้อจำกัดของเครื่อง ให้ใช้ขั้นตอน PDF ในเครื่อง |
| PDF แสดงเดือนก่อนหน้า | ตรวจว่า URL ใช้ `/demo/monthly.pdf?month=2026-11` และเปิดไฟล์ชื่อ `money-insight-monthly-2026-11.pdf` |
| Discord webhook มีข้อผิดพลาด | เดโมใช้ GET เท่านั้น หากมีข้อผิดพลาด webhook แสดงว่ามีขั้นส่งถูกเรียก ให้หยุดการรันนั้นและกลับไปที่โหนด GET แยก ซ่อน URL และ credential จากจอที่แชร์ |
