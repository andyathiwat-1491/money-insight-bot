function Read-ReusableReportSecret([string]$Path) {
    if (Test-Path -LiteralPath $Path -PathType Leaf) {
        return ConvertTo-SecureString ((Get-Content -LiteralPath $Path -Raw).Trim())
    }
}

function Invoke-TestReportValidationRetry {
    param(
        [string]$Label,
        [scriptblock]$Validate,
        [scriptblock]$Correct,
        [scriptblock]$ReadRetry = { Read-Host 'กด Enter เพื่อลองขั้นตอนเดิม หรือพิมพ์ Q เพื่อหยุด' }
    )

    $invalidAttempts = 0
    while ($invalidAttempts -lt 3) {
        $result = & $Validate
        if ($result.Diagnostic) { Write-Host $result.Diagnostic }
        switch ([int]$result.Code) {
            0 {
                Write-Host "ผ่านการตรวจสอบ: $Label"
                return $result.Output
            }
            { $_ -in 10, 11, 12 } {
                $invalidAttempts++
                $remaining = 3 - $invalidAttempts
                if ($remaining -eq 0) {
                    throw "ตรวจสอบไม่ผ่านหลังครบ 3 ครั้ง: $Label"
                }
                Write-Host "ต้องแก้ข้อมูลขั้นตอน $Label | เหลือ $remaining ครั้ง"
                & $Correct $result.Code $invalidAttempts
            }
            { $_ -in 20, 21, 22 } {
                $detail = switch ([int]$result.Code) {
                    20 { 'เครือข่ายขัดข้องหรือหมดเวลา' }
                    21 { 'บริการจำกัดจำนวนคำขอ โปรดรอตามที่บริการกำหนดก่อนลองใหม่' }
                    22 { 'เซิร์ฟเวอร์ปลายทางขัดข้องชั่วคราว' }
                }
                Write-Host "$Label | $detail | ไม่นับเป็นการกรอกผิด"
                if ((& $ReadRetry) -ne '') { throw "หยุดการตรวจสอบขั้นตอน $Label" }
            }
            24 { throw "ตรวจสอบการตั้งค่าหรือ mapping ไม่สำเร็จ: $Label" }
            default { throw "บริการตอบกลับผิดปกติในขั้นตอน $Label กรุณาตรวจการตั้งค่าหรือสถานะบริการ" }
        }
    }
}
