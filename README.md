# Trợ lý hóa đơn – lấy XML gốc hóa đơn đầu vào cho nhà thuốc

Mẹ chỉ cần **gửi file PDF hoặc chụp ảnh hóa đơn** (qua Telegram trên điện thoại), hoặc **kéo PDF vào một thư mục trên Desktop**.
Chương trình sẽ:

1. Đọc hóa đơn để lấy MST người bán, ký hiệu, số hóa đơn (PDF đọc trực tiếp, ảnh chụp thì dùng AI đọc).
2. Đăng nhập **hoadondientu.gdt.gov.vn** bằng tài khoản của nhà thuốc và **tải file XML gốc** của đúng hóa đơn đó
   (file XML có chữ ký số của người bán và mã của cơ quan thuế — đây mới là hóa đơn có giá trị pháp lý).
3. Kiểm tra: đúng MST nhà thuốc là người mua, khớp số / ký hiệu / tổng tiền với PDF, hóa đơn có bị hủy hay thay thế không.
4. Lưu vào `Desktop\Hóa đơn\2. File XML\<năm-tháng>\` và gửi lại file XML qua Telegram.
5. (Tùy chọn) Tự mở BEEC và nhập file XML.

> ⚠️ Chương trình **không bao giờ tự tạo hay sửa file XML**. XML luôn là bản gốc lấy từ cổng thuế
> (hoặc file nhà cung cấp đính kèm). Tạo XML từ PDF là làm giả dữ liệu hóa đơn, BEEC/cơ quan thuế sẽ phát hiện vì sai chữ ký số.

---

## Những điều cần biết trước

- **Captcha do người gõ.** Mỗi lần đăng nhập cổng thuế, bot gửi ảnh captcha để mẹ gõ (khoảng 6 ký tự).
  Phiên đăng nhập dùng được một lúc rồi hết hạn, nên khoảng mỗi lần ngồi xử lý hóa đơn mẹ gõ 1 lần.
  Chương trình không tự giải captcha của cổng thuế.
- **Cổng thuế không có API công khai.** Chương trình gọi đúng những gì trang web cổng thuế gọi
  (theo các công cụ mã nguồn mở đã kiểm chứng tới 10/2026). Nếu thuế đổi web, có thể phải sửa file `trolyhoadon/gdt.py`.
- **Nên chạy trên máy ở Việt Nam** (máy của mẹ): cổng thuế hay chặn truy cập từ nước ngoài.
- **Sai mật khẩu cổng thuế** → chương trình dừng đăng nhập 6 tiếng để tránh tài khoản bị khóa. Gửi lại mật khẩu đúng bằng `/matkhau` trên Telegram (tự mở khóa).
- **Hóa đơn không mã / máy tính tiền**: cổng thuế thường không có XML gốc → bot báo và gợi ý mã tra cứu để tải tay, hoặc xin nhà cung cấp gửi XML.
  Nếu PDF của nhà cung cấp có **đính kèm sẵn file XML** bên trong, chương trình tự lấy ra dùng.
- **BEEC**: phần mềm nhà thuốc của BeeCSoft (beecsoft.com, hotline 0902.000.576). Không có tài liệu API công khai,
  nên phần tự nhập vào BEEC là "bấm hộ" bằng trình duyệt, **mặc định TẮT** — cần ghi lại thao tác một lần trên máy thật (xem cuối file).

---

## Cài lên máy của mẹ – 1 lần bấm

**Cách 1 (khuyên dùng): file cài đặt riêng `CaiDat-TroLyHoaDon.cmd`.** File này đã chứa sẵn token bot, MST và tài khoản Telegram
được phép dùng bot. Nó chứa token nên **không đưa lên git, không gửi cho người ngoài** (đã chặn trong `.gitignore`).

1. Chép file vào máy mẹ (AnyDesk, Zalo, USB… nếu Zalo chặn file .cmd thì nén zip).
2. Bấm đúp. Windows hỏi "Windows protected your PC" thì bấm **More info → Run anyway** (hoặc **Run**).
3. Chờ khoảng 5 phút. File tự làm hết: cài Python (nếu chưa có), tải mã nguồn mới nhất từ GitHub (không cần Git),
   cài thư viện, nạp cấu hình, cho tự chạy khi mở máy, kiểm tra kết nối cổng thuế, rồi bật chương trình.
4. Bot nhắn về điện thoại: *"Trợ lý hóa đơn đã cài xong…"* kèm danh sách còn thiếu (thường là mật khẩu cổng thuế).
5. Trên điện thoại gửi cho bot: `/matkhau <mật khẩu cổng thuế>` → xong. Không cần đụng vào máy mẹ nữa.

Tạo lại file cài đặt (VD đổi bot): `python3 -m trolyhoadon make-installer --mst <MST> --chat-ids <mã chat>` (thêm `--ask-password` để gói luôn mật khẩu).

**Cách 2: không có file riêng.** Trên máy mẹ mở **PowerShell** và dán:

```powershell
irm https://raw.githubusercontent.com/doxuta/tro-ly-hoa-don/main/cai-dat.ps1 | iex
```

Nó hỏi token bot → dán vào. Sau đó trên Telegram gõ `/start <mã ghép đôi>` (mã hiện trong cửa sổ chương trình), rồi `/mst`, `/matkhau`.

- Chương trình nằm ở `C:\Users\<tên>\TroLyHoaDon`, tự chạy (thu nhỏ) mỗi khi mở máy. Chỉ chạy 1 bản cùng lúc.
- **Cập nhật bản mới:** bấm đúp `cap-nhat.bat` trong thư mục đó (tự tắt bản cũ, tải bản mới, cài thư viện, bật lại).
- `config.toml` và `du-lieu\` (lịch sử, phiên đăng nhập) không bị cập nhật ghi đè.
- Máy phải **đang bật** thì bot mới trả lời. Tin gửi lúc máy tắt (trong vòng 24 giờ) sẽ được xử lý khi mở máy.

## Quản lý từ xa bằng điện thoại

Gõ cho bot (chỉ các điện thoại đã được phép):

| Lệnh | Việc |
|---|---|
| `/kiemtra` | Máy nhà thuốc đã đủ chưa: MST, mật khẩu, kết nối cổng thuế, khóa API, BEEC… |
| `/matkhau <mật khẩu>` | Lưu mật khẩu cổng thuế vào máy mẹ (Windows Credential Manager). Bot **xóa tin nhắn chứa mật khẩu** ngay. |
| `/mst <số>` | Đổi MST hộ kinh doanh. |
| `/khoaapi <khóa>` | Khóa API Claude để đọc **ảnh chụp** hóa đơn (tùy chọn). Bot xóa tin nhắn chứa khóa. |
| `/dangnhaplai` | Xóa phiên cổng thuế cũ (sau khi đổi mật khẩu). |
| `/thang [MM/YYYY]` | Lấy tất cả hóa đơn mua vào của tháng. |

**Thêm điện thoại mới** (VD của mẹ): mở bot, bấm **Start** → điện thoại đã được phép nhận câu hỏi *"… muốn dùng bot. Cho phép?"* → bấm **Cho phép**.

## Cài thủ công / thử trên máy ảo

Cần: tài khoản cổng thuế của mẹ (tên đăng nhập = MST), bot Telegram (`@BotFather` → `/newbot` → token),
*(tùy chọn)* khóa API Claude để đọc ảnh chụp.

1. Lấy mã nguồn (`git clone https://github.com/doxuta/tro-ly-hoa-don.git` hoặc tải zip).
2. Bấm đúp lần lượt: `cai-dat.bat` (cài Python + thư viện) → `thiet-lap.bat` (MST, mật khẩu, token…, lưu trong Windows Credential Manager)
   → `kiem-tra.bat` → `tu-dong-chay.bat` (tự chạy khi mở máy) → `chay.bat` (hiện mã ghép đôi; trên điện thoại gõ `/start <mã>`).
3. Gửi một file PDF hóa đơn thật vào bot → gõ captcha → nhận file XML → **mở BEEC nhập thử file XML đó**
   (bước quan trọng nhất: BEEC có nhận XML lấy từ cổng thuế không).

Không cần Telegram cũng được: kéo PDF vào `Desktop\Hóa đơn\1. Thả hóa đơn vào đây` → cửa sổ hỏi captcha → XML ra ở `2. File XML`.
Lấy hết hóa đơn một tháng trên máy tính: `lay-ca-thang.bat`. Ghép thêm điện thoại bằng mã: `ghep-doi-dien-thoai.bat`.

---

## Hướng dẫn cho mẹ (gửi mẹ đoạn này)

**Trên điện thoại (Telegram):**
1. Nhà cung cấp gửi PDF qua Zalo → bấm giữ file → **Chia sẻ** → chọn **Telegram** → chọn bot hóa đơn.
   (Hoặc mở bot, bấm 📎 chọn file / chụp ảnh hóa đơn.)
2. Nếu bot gửi **ảnh mã captcha** → gõ đúng các chữ và số trong ảnh rồi gửi. Không rõ thì bấm **Đổi mã khác**.
3. Bot trả lời ✅ kèm **file XML** → mở BEEC nhập file đó (hoặc BEEC đã tự nhập nếu đã bật).
4. Bot báo ⚠️/❌ thì đọc lời nhắn: thường là hóa đơn không có XML trên cổng thuế → xin nhà cung cấp gửi file XML.

**Trên máy tính:** kéo file PDF vào thư mục **Desktop → Hóa đơn → 1. Thả hóa đơn vào đây**.
File XML sẽ nằm trong **2. File XML → tháng**. Có cửa sổ hỏi mã thì gõ mã trong hình.

**Lệnh trong bot:** `/thang` lấy tất cả hóa đơn mua vào trong tháng (kể cả nhà cung cấp quên gửi PDF) · `/thang 11/2026` cho tháng khác · `/ganday` xem hóa đơn vừa xử lý · `/huongdan`.

---

## Bật tự nhập vào BEEC (làm sau khi đã thử nhập tay thành công)

1. Lấy địa chỉ trang BEEC mẹ đang dùng (biểu tượng "PHẦN MỀM LIÊN THÔNG..." trên Desktop mở trang nào).
2. Chạy `ghi-buoc-beec.bat <địa chỉ BEEC>` → Chrome mở ra kèm cửa sổ *Playwright Inspector*.
   Đăng nhập, rồi làm đúng một lần thao tác nhập file XML. Inspector ghi lại từng bước kèm selector.
3. Mở `config.toml`, mục `[beec]`: điền `start_url`, các bước `login_steps` và `import_steps` theo selector vừa ghi
   (đã có mẫu và chú thích trong file), đặt `enabled = true`.
4. Lưu tài khoản BEEC bằng `thiet-lap.bat` (mục 5).
5. Để `headless = false` lúc đầu để nhìn Chrome làm việc. Lỗi thì có ảnh chụp màn hình trong `du-lieu\beec-loi\`.

Các bước hỗ trợ: `goto`, `click`, `fill`, `upload`, `upload_via_chooser`, `press`, `wait_for`, `wait_ms`, `expect_text`, `fail_if`.
Biến: `{xml}`, `{username}`, `{password}`. Hóa đơn có điểm không khớp hoặc đã bị hủy/thay thế thì **không** tự nhập.

Nên hỏi thêm BEEC (Zalo hỗ trợ trong phần mềm): BEEC có tự lấy hóa đơn đầu vào từ cổng thuế không, và có API cho phần mềm khác đẩy dữ liệu vào không.
Có API thì nên thay phần "bấm hộ" bằng gọi API cho chắc.

---

## Xử lý sự cố

| Thông báo | Cách xử lý |
|---|---|
| `Cổng thuế chặn yêu cầu (tường lửa)` | Cổng thuế đổi cách hoạt động → cần sửa `gdt.py` (xem các header trong `_headers`). |
| `Cổng thuế từ chối đăng nhập` | Sai mật khẩu → gửi `/matkhau <mật khẩu đúng>` cho bot. |
| `Không kết nối được cổng thuế` | Kiểm tra mạng; thử `python -m trolyhoadon captcha`. Lỗi chứng chỉ SSL: thử `verify_tls = false` trong `[gdt]` (chỉ khi cần). |
| `Cổng thuế không có XML gốc` | Hóa đơn không mã / máy tính tiền → xin XML từ nhà cung cấp, hoặc tải tay bằng mã tra cứu bot gợi ý. |
| `MST người mua ... KHÔNG phải MST của nhà thuốc` | Hóa đơn xuất sai người mua → báo nhà cung cấp điều chỉnh; file nằm trong `2. File XML\Cần xem lại`. |
| Ảnh chụp không đọc được | Chưa có khóa API Claude, hoặc ảnh mờ → gửi PDF. |

Nhật ký chi tiết: `du-lieu\nhat-ky\trolyhoadon.log`. Tóm tắt từng file: `Desktop\Hóa đơn\Nhật ký xử lý.txt`.

## Bảo mật

- Mật khẩu cổng thuế, token bot, khóa API, tài khoản BEEC: lưu trong Windows Credential Manager (tên `TroLyHoaDon`).
- Chỉ điện thoại đã được phép mới dùng được bot. Người lạ bấm Start chỉ tạo yêu cầu, phải được bấm **Cho phép** từ điện thoại đã có quyền.
- File `CaiDat-TroLyHoaDon.cmd` chứa token bot (và mật khẩu nếu đã gói vào): giữ riêng, xóa sau khi cài.
- `du-lieu\` chứa phiên đăng nhập cổng thuế và lịch sử hóa đơn; `config.toml` chứa MST. **Đừng đưa hai thứ này lên GitHub công khai** (đã có `.gitignore`).

## Cho lập trình viên

```
trolyhoadon/
  extract_text.py   đọc PDF (regex chịu được nhiều mẫu hóa đơn), lấy XML đính kèm trong PDF
  vision.py         đọc ảnh chụp bằng Claude API
  gdt.py            client cổng thuế: captcha, đăng nhập, export-xml (ZIP), danh sách mua vào
  xml_invoice.py    đọc XML TT78 (defusedxml), đối chiếu với PDF
  pipeline.py       luồng chính, chống trùng, kiểm tra trạng thái hủy/thay thế, lưu file
  telegram_bot.py   bot (ghép đôi, nhận file, hỏi captcha, /thang, /ganday)
  desktop_ui.py     cửa sổ captcha/thông báo (Tkinter)
  watcher.py        theo dõi thư mục trên Desktop
  beec.py           Playwright "bấm hộ" BEEC theo các bước trong config.toml
  app.py, __main__.py   chạy chương trình, dòng lệnh (make-installer, apply-setup, ...)
cai-dat.ps1         bộ cài/cập nhật tự động cho Windows (ASCII, chạy được bằng irm | iex)
tests/              51 bài test (cổng thuế giả, BEEC giả, bot, bộ cài, PDF thật)
```

Chạy test: `pip install -r requirements.txt -r requirements-dev.txt` rồi `python -m pytest`.
Test dùng PDF thật sẽ bỏ qua nếu không có file mẫu: chép một PDF hóa đơn vào `tests/fixtures/hoa-don-mau.pdf` (đã .gitignore) hoặc đặt biến `TLHD_SAMPLE_PDF`. Test BEEC cần Google Chrome.
