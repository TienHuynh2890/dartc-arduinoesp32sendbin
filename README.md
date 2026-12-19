# dartc-arduinoesp32sendbin

CLI nạp code cho ESP32-C6: chọn sketch `.ino`, đặt tên, build ra `.bin` một lần
rồi tái sử dụng cho những lần nạp sau. Nếu sketch thay đổi, tool tự phát hiện và
build lại `.bin` trước khi nạp.

Tool cũ `dartc-readserial` được giữ nguyên và gọi qua subcommand `serial`.

## Cài đặt

```bash
cd ~/Projects/dartc-arduinoesp32sendbin
./install.sh
```

Lệnh `dartc-arduinoesp32sendbin` sẽ nằm trong `~/.local/bin`.

## Dùng nhanh

```bash
# 1. Thêm sketch và đặt tên (ví dụ tên "blink")
dartc-arduinoesp32sendbin add blink ~/Arduino/Blink

# 2. Nạp: lần đầu tự build .bin, các lần sau dùng lại
dartc-arduinoesp32sendbin flash blink

# 3. Xem serial (chuyển tiếp sang dartc-readserial)
dartc-arduinoesp32sendbin serial
```

Không nhớ tên? Bỏ tên đi để chọn bằng menu:

```bash
dartc-arduinoesp32sendbin flash
```

Cắm nhiều loại board? Thêm `-d` để chọn board đích:

```bash
dartc-arduinoesp32sendbin flash c6wifi -d c6     # ESP32-C6
dartc-arduinoesp32sendbin flash c6wifi -d c3     # ESP32-C3
dartc-arduinoesp32sendbin flash c6wifi -d wroom  # ESP32 WROOM
dartc-arduinoesp32sendbin flash c6wifi -d        # mở menu chọn board
```

`-d` đổi FQBN của profile và tự build lại nếu board khác lần trước.
Vẫn chỉ định cổng nạp bằng `-p` như cũ.

Thêm sketch mà không nhớ đường dẫn? Bỏ luôn đường dẫn:

```bash
dartc-arduinoesp32sendbin add blink
```

## Các lệnh

```text
dartc-arduinoesp32sendbin <lệnh> [tùy chọn]

Quản lý code
  add <tên> [sketch]   thêm sketch + đặt tên (--fqbn, --flash-baud, --build)
  list, ls             liệt kê profile; --check để biết .bin có cũ không
  remove, rm <tên>     xoá profile + cache
  rename, mv <cũ> <mới> đổi tên
  use <tên>            đặt profile mặc định
  info [tên]           chi tiết, hash, trạng thái .bin
  edit [tên]           mở sketch bằng LazyVim/nvim (alias: open, code, vim)

Build và nạp
  build [tên]          build .bin; --force build lại; --all build tất cả
  flash [tên]          build nếu cần rồi nạp
    -p, --port         cổng serial (mặc định tự tìm ESP32)
    -d, --device [board] chọn board: esp32c6, c3, wroom, esp32s3… (bỏ trống mở menu)
    -b, --baud         baud nạp (mặc định 460800)
    --no-build         dùng .bin cũ dù sketch đã đổi
    --force-build      build lại dù không đổi
    --erase            xoá toàn bộ flash trước khi nạp
    --dry-run          chỉ in lệnh nạp, không chạy
    -e, --edit         mở sketch bằng LazyVim trước, thoát thì build lại nếu đổi rồi nạp
  send, nap            alias của flash

Serial và kiểm tra
  serial [tham số]     mở dartc-readserial (tool cũ); alias: monitor, dartc-serial
  ports                liệt kê cổng serial
  clean [tên]          xoá cache build (--all: tất cả)
  doctor               kiểm tra arduino-cli, esptool, cổng serial
```

## Mở code bằng LazyVim

Mặc định tool dùng `nvim` (LazyVim) nếu có:

```bash
# Chỉ mở code
dartc-arduinoesp32sendbin edit reed

# Mở code trước, thoát editor (:wq) thì tự build lại nếu có sửa rồi nạp
dartc-arduinoesp32sendbin flash reed --edit

# Thêm sketch và mở luôn
dartc-arduinoesp32sendbin add blink ~/Arduino/Blink --edit
```

Đổi editor:

```bash
DARTC_EDITOR="nvim -u ~/.config/nvim/init.lua" dartc-arduinoesp32sendbin edit reed
DARTC_EDITOR=vim dartc-arduinoesp32sendbin edit reed
```

Thứ tự chọn editor: `DARTC_EDITOR` → `nvim` (LazyVim) → `VISUAL` → `EDITOR` → `vim`.

## Autocomplete (bash)

`install.sh` tự cài completion vào
`~/.local/share/bash-completion/completions/dartc-arduinoesp32sendbin`.
Mở terminal mới rồi gõ `<Tab>`:

```bash
dartc-arduinoesp32sendbin <Tab>          # danh sách lệnh
dartc-arduinoesp32sendbin flash <Tab>    # tên các profile
dartc-arduinoesp32sendbin flash re<Tab>   # tự điền "reed"
dartc-arduinoesp32sendbin flash reed -p <Tab>  # cổng serial
dartc-arduinoesp32sendbin flash c6wifi -d <Tab>  # board: esp32c6, c3, wroom…
dartc-arduinoesp32sendbin flash --device=<Tab>   # dạng --device=c6
dartc-arduinoesp32sendbin edit <Tab>     # tên profile để mở bằng LazyVim
dartc-arduinoesp32sendbin flash reed --<Tab>   # có cả --edit
dartc-arduinoesp32sendbin add blink ~/Arduino/<Tab>  # sketch
dartc-arduinoesp32sendbin serial <Tab>   # tùy chọn của dartc-readserial
```

Nếu terminal đang mở không nhận, nạp lại thủ công:

```bash
source ~/.local/share/bash-completion/completions/dartc-arduinoesp32sendbin
```

## Cách hoạt động

- Profile lưu trong `~/.local/share/dartc-arduinoesp32sendbin/profiles.json`.
- Build cache ở `~/.local/share/dartc-arduinoesp32sendbin/cache/<tên>/`.
- Mỗi lần nạp, tool băm toàn bộ file nguồn trong thư mục sketch (trừ `.bin`,
  `.elf`, `.map`, `.hex`). Hash khác với lần build trước → build lại.
- Board mặc định: `esp32:esp32:esp32c6:CDCOnBoot=cdc` (ESP32-C6 Dev Module,
  bật CDC On Boot để `Serial` xuất ra USB cho `dartc-readserial` đọc được).
- Profile cũ dùng `esp32:esp32:esp32c6` được tự nâng cấp thêm `CDCOnBoot=cdc`
  và build lại khi nạp.
- Khi nạp, tool đọc `flash_args` do Arduino core tạo ra và nạp từng phần
  (bootloader, partitions, boot_app0, app) đúng offset bằng `esptool`.
  Vùng NVS không bị ghi đè, nên cấu hình/WiFi trên board được giữ nguyên.
- File `.merged.bin` vẫn được giữ trong cache để bạn dùng cho tool khác
  (ví dụ ESP Web Tools); chỉ dùng làm phương án dự phòng khi thiếu `flash_args`.

## Đổi board / FQBN

```bash
dartc-arduinoesp32sendbin add c3 ~/Arduino/ESP32C3_Test --fqbn esp32:esp32:esp32c3
```

Xem danh sách board:

```bash
/opt/arduino-ide/resources/app/lib/backend/resources/arduino-cli board listall | grep -i esp32c6
```

Muốn tắt CDC On Boot (chỉ dùng UART0, không xuất ra USB):

```bash
dartc-arduinoesp32sendbin add uart ~/Arduino/MySketch \
  --fqbn "esp32:esp32:esp32c6:CDCOnBoot=default"
```

## Biến môi trường

| Biến | Ý nghĩa |
| --- | --- |
| `ARDUINO_CLI` | đường dẫn `arduino-cli` |
| `ESPTOOL` | đường dẫn `esptool` |
| `DARTC_READSERIAL` | đường dẫn `dartc-readserial` |
| `DARTC_EDITOR` | editor dùng cho `edit`/`--edit` (mặc định `nvim`) |
| `DARTC_ESP_STATE` | đổi thư mục lưu profile/cache |
