# SerialBoot PC 3.0

[English setup and usage](../README.md#run-the-example) · [راهنمای فارسی](../README.fa.md)

From this directory, install the packages in `requirements.txt` and run `python -m rs485_flasher gui`. Use `python -m rs485_flasher --help` for CLI commands. Version 3 requires a matching resident loader. Keep both generated key files private.

## راهنمای نرم‌افزار


این ابزار فقط با پروتکل امن نسخهٔ ۳ ارتباط می‌گیرد. هماهنگی شمارنده به صورت خودکار انجام می‌شود. بعد از ریست برد عملیات جدید را آغاز کنید. کلیدهای قبلی قابل استفاده‌اند اگر شمارندهٔ نسخهٔ ۳ پاک یا عقب برده نشده باشد.

از ریشهٔ مخزن اجرا کنید.

```powershell
py -m pip install -r PC_Software/requirements.txt
cd PC_Software
py -m rs485_flasher gui
```

همچنین می‌توانید run_gui.bat را اجرا کنید. پورت COM، سرعت، پاریتی و بیت توقف را با برد هماهنگ کنید. Link key فایل private/link.key است. برای BIN یا HEX، فایل private/image.key را به‌عنوان کلید فریمور بارگذاری کنید. برای بستهٔ آمادهٔ EFW تنها link.key لازم است.

برای نصب اول، برد فاقد برنامهٔ معتبر در حالت دریافت منتظر می‌ماند. برای برد دارای برنامه از Wait و ریست برد، فرمان سرویس اختصاصی خودتان یا Wake app استفاده کنید. Wake app نیاز به گیرندهٔ bl_app نسخهٔ ۳، ارسال پاسخ از طریق service_send و فعال بودن مجوز سرویس دارد. اگر دستگاه از قبل در بوت‌لودر است Wake app را غیرفعال کنید. Device info مشخصات را می‌خواند. Flash برنامهٔ قبلی را پس از تأیید هدر پاک می‌کند. در صورت قطع برق دوباره از ابتدا ارسال کنید.

نمونه‌ها از داخل همین پوشه اجرا می‌شوند. شماره پورت و فایل را جایگزین کنید.

```powershell
py -m rs485_flasher ports
py -m rs485_flasher info -p COM5 --link-key ../private/link.key --wait 10
py -m rs485_flasher flash app.bin -p COM5 --link-key ../private/link.key --key-file ../private/image.key --fw-version 1.2.0
py -m rs485_flasher pack app.hex -o app.efw --key-file ../private/image.key --fw-version 1.2.0
py -m rs485_flasher flash app.efw -p COM5 --link-key ../private/link.key --wake --wait 5
py -m rs485_flasher run -p COM5 --link-key ../private/link.key -b 115200 --parity N --stopbits 2
```

برای هدفی با نقشهٔ حافظهٔ متفاوت هنگام pack از --app-address و --app-size استفاده کنید. برای ساخت بسته فقط به کلید تصویر نیاز دارید. link.key مجوز ارتباط با برد را فراهم می‌کند، بنابراین آن را هم محرمانه نگه دارید. برای کلیدهای جدید از provision.py و یک پوشهٔ جدید استفاده کنید. هیچ کلیدی روی سریال فرستاده نمی‌شود.

اگر پاسخی دریافت نشد، ابتدا حضور دستگاه در حالت بوت، انتخاب پورت و یکسان بودن پارامترهای UART و کلید ارتباط را بررسی کنید. دستگاه به پیام با کلید ارتباطی نادرست پاسخ نمی‌دهد. خطای AUTH_FAILED در آپدیت به کلید تصویر یا خرابی بسته مربوط است.
