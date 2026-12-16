# SoundPlayer 2.0

โปรแกรมเล่นสื่อและเครื่องมือจัดการเสียง/เอกสารสำหรับ Windows ที่ออกแบบมาให้รองรับการใช้งานร่วมกับโปรแกรมอ่านหน้าจอ (Screen Reader / Accessibility) อย่างเต็มรูปแบบ

Accessible media player, voice recorder, PDF-to-Word converter, AI vocal separator, and media utility for Windows.

---

## ดาวน์โหลดและติดตั้ง (Download for Windows)

1. ไปที่หน้า [Releases v2.0.0](https://github.com/tawuttichai2540-sys/soundplayer-pro/releases/tag/v2.0.0)
2. ดาวน์โหลดไฟล์ **`SoundPlayer_2.0_Setup.exe`**
3. ดับเบิลคลิกไฟล์เพื่อติดตั้งบน Windows (64-bit) และใช้งานได้ทันที

---

## ความสามารถหลัก (Features)

- **รองรับโปรแกรมอ่านหน้าจอ (Accessible UI):** พัฒนาด้วย `wxPython` พร้อมระบบ UIA (`accessibility.py`) ใช้งานด้วยคีย์บอร์ดและ Screen Reader ได้สะดวก
- **เล่นเสียงและสื่อออนไลน์ (Audio, Radio & TV):** เล่นไฟล์เสียง/วิดีโอในเครื่อง ฟังวิทยุออนไลน์ (`radio_stations.py`) และทีวีออนไลน์ (`tv_channels.py`)
- **ดาวน์โหลดสื่อ (Media Downloader):** ดาวน์โหลดเสียง/วิดีโอด้วย `yt-dlp` (`downloader.py`)
- **บันทึกเสียง (Voice Recorder):** อัดเสียงจากไมโครโฟนได้โดยตรง (`voice_recorder.py`)
- **ตัดต่อเสียง (Audio Editor):** ตัด (Trim/Cut), ต่อไฟล์เสียง (Merge), ใส่ Fade In/Out, ปรับ Gain/Speed/Normalize (`audio_editor.py`)
- **แยกเสียงร้องด้วย AI (AI Vocal Separator):** แยกเสียงร้องและดนตรีด้วย `demucs` (`vocal_separator.py`)
- **ถอดเสียงและคำบรรยาย AI (Transcription & AI Description):** ถอดข้อความจากเสียงด้วย `openai-whisper` (`transcriber.py`) และสร้างคำอธิบายด้วย AI (`ai_describer.py`)
- **แปลงไฟล์ PDF เป็น Word (PDF to Word):** แปลงเอกสาร `.pdf` เป็น `.docx` ด้วย `pdf2docx`, `pymupdf` และ Windows OCR (`pdf_converter.py`)

---

## สนับสนุนผู้พัฒนา (Support / Donate)

หากใช้งานแล้วถูกใจ สามารถร่วมสนับสนุนค่าพัฒนาโปรแกรมได้ผ่านช่องทางด้านล่าง ขอบคุณทุกการสนับสนุนครับ!

- **เว็บไซต์ทางการ (Official Website):** https://tawuttichai2540-sys.github.io/
- **Gumroad (สนับสนุน / ซื้อ License Key ทั่วโลกผ่านบัตร):** https://tawuttichai.gumroad.com/

If you find SoundPlayer helpful, you can support the developer via the link above or the **Donate (`Alt+Q`)** / **License** buttons inside the application.

---

## ผู้พัฒนา (Developer)

- **Wuttichai Sinlapachai**

---

## การทดลองใช้และการเปิดใช้งาน (Trial & License)

- สามารถทดลองใช้ฟีเจอร์เสริม (YouTube Download, AI Vocal Separator, Whisper Transcription, PDF to Word, Voice Recorder, Audio Editor, AI Scene Description) ได้ฟรีฟีเจอร์ละ **3 ครั้ง**
- การเล่นไฟล์เสียง/วิดีโอในเครื่องและ Playlist ใช้งานได้ไม่จำกัด
- สั่งซื้อ License Key ได้ที่: https://tawuttichai.gumroad.com/ แล้วนำมากรอกในปุ่ม **License** ภายในโปรแกรมเพื่อปลดล็อกใช้งานไม่จำกัดทุกฟีเจอร์
