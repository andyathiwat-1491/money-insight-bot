# 01 เตรียม Windows และเครื่องมือ

**เป้าหมาย** เตรียมเครื่องให้รัน Python และดาวน์โหลดซอร์สโค้ดได้ แม้ยังไม่มีบัญชีคลาวด์

**สิ่งที่ต้องมี** Windows 10 หรือ 11 ที่อัปเดตแล้ว สิทธิ์ติดตั้งโปรแกรม พื้นที่ว่างและอินเทอร์เน็ต ใช้บัญชี Windows ของตัวเอง โหมด Demo ไม่ต้องสมัคร Atlas หรือ Supabase

1. ดาวน์โหลด **Python 3.13** จากเว็บไซต์ทางการ เลือกตัวติดตั้ง Windows ที่ตรงกับเครื่อง ถ้าตัวติดตั้งมี **Add Python to PATH** ให้เลือกไว้ โครงการตรวจบน Python 3.13.9
2. ติดตั้ง **Git for Windows** เพื่อใช้คำสั่งดาวน์โหลดและอัปเดตโค้ด เลือกให้ใช้ Git จาก command line ได้
3. ติดตั้ง **VS Code** สำหรับเปิดไฟล์และ Terminal ในตัว เปิดเมนู **Terminal → New Terminal** เลือกโปรไฟล์ **PowerShell** จากลูกศรข้างเครื่องหมายบวก
4. ปิดแล้วเปิด Terminal ใหม่หลังติดตั้ง จากนั้นพิมพ์ทีละบรรทัด กด Enter หลังแต่ละบรรทัด

```powershell
python --version
git --version
code --version
```

**ผลที่คาดและวิธีตรวจ** Python แสดง `3.13.x` ส่วน Git และ VS Code แสดงเลขเวอร์ชัน ถ้า `code` ไม่พบ ให้เปิด VS Code จาก Start Menu ได้

**เมื่อผิดพลาด** ถ้า `python` เปิด Microsoft Store หรือได้คนละเวอร์ชัน ให้ตรวจด้วย `Get-Command python -All` และแก้ตัวติดตั้งหรือ PATH ก่อนทำต่อ ถ้าขึ้น `not recognized` ให้เริ่มจากเปิด Terminal ใหม่ ไม่ต้องเปลี่ยนนโยบายรันสคริปต์ของเครื่อง

**ภาพที่ควรจับ** Terminal ที่แสดงเลขเวอร์ชันทั้งสาม ตัดชื่อบัญชีและพาธส่วนตัวออก ยังไม่มีไฟล์ภาพประกอบจัดเตรียมไว้

ดาวน์โหลดจากเว็บไซต์ทางการ [Python สำหรับ Windows](https://www.python.org/downloads/windows/) · [Git for Windows](https://git-scm.com/download/win) · [VS Code](https://code.visualstudio.com/download)

[ต่อไป 02 ดาวน์โหลดโค้ดและติดตั้งไลบรารี](02-download-and-python.md)
