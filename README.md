**English** · [فارسی](README.fa.md)

# SerialBoot 3.0

[Download the Windows x64 flasher](https://github.com/zamanimahdi/SerialBoot/releases/download/v3.0.0/SerialBoot.exe) · [Release notes and SHA-256](https://github.com/zamanimahdi/SerialBoot/releases/tag/v3.0.0)

The standalone Windows app runs without Python. Select your own link key and, for raw images, the image key. The executable is unsigned.

SerialBoot updates Cortex-M firmware over UART or half-duplex RS-485. The repository includes a resident C bootloader, a small application listener, a Python CLI and desktop flasher, and a buildable STM32G030F6 example.

The reference board uses **USART1, 57600 baud, 8E1**. The STM32G030 application starts at **0x08004000** and has **16 KiB** available. The resident loader must be installed once using a hardware programmer. Subsequent application updates travel over serial.

[Build and install](#build-and-install) · [Run the example](#run-the-example) · [Integrate an existing application](#integrate-an-existing-application) · [Port the loader](#port-the-loader) · [Security](#security) · [Tests](#tests)

## Choose the integration

| Goal | Files or target |
|---|---|
| Install the reference loader | [Board configuration](Core/Inc/bl_config.h) and [bootloader linker script](STM32G030F6PX_FLASH.ld) |
| Enter update mode from an existing service menu | [boot_request.h](Core/Inc/boot_request.h) |
| Let the desktop tool request service mode | `serialboot_app`, [adapter](SerialBoot/example_app.c) and [example main](examples/stm32g030/main.c) |
| Use a different Cortex-M board | `serialboot_core` and the [board interface](Core/Inc/bl_port.h) |
| Inspect the wire format | [Frame layout](Core/Inc/usart_functions.h), [commands](Core/Inc/software_update.h) and [host protocol](PC_Software/rs485_flasher/secure.py) |

## Build and install

Install Arm GNU Toolchain 14.2 or newer (including `arm-none-eabi-gcc`, newlib-nano and binutils), Ninja, CMake 3.22+ and Python 3.9+ with Tk for the GUI. Run from the repository root. On Windows, `py` can replace `python`.

```sh
python -m pip install -r PC_Software/requirements.txt
python PC_Software/provision.py
cmake --preset Release
cmake --build --preset Release --target STM32G030F6Px serialboot_demo
```

Run provisioning **once per key set**. It refuses to overwrite an existing directory. To reuse keys, skip that step and point CMake at their headers with `-DBL_KEY_DIR=/absolute/path/to/keys`. Back up the directory securely.

| Generated file | Where it belongs |
|---|---|
| `private/image.key` | Image packaging workstation |
| `private/link.key` | Authorized service workstation |
| `private/aes_key.h` | Resident bootloader build only |
| `private/link_key.h` | Resident loader and optional application listener |

1. Check the memory map and board pins below. Start with a spare, compatible board.
2. Program `build/Release/STM32G030F6Px.hex` using an SWD programmer. On first installation the two journal pages must be erased. On subsequent installations preserve them.
3. Connect the matching adapter and reset. With no valid application the loader waits for a new image. A previously installed valid application normally starts after 500 ms.

**Keep raw firmware, maps, archives containing key material and private headers out of public releases.** The loader contains both keys. The listener demo contains the link key. The source repository intentionally ships neither generated binaries nor operational keys.

## Run the example

The [demo](examples/stm32g030/main.c) toggles PA11 every 500 ms. PA0 is an input with a pull-up. Only hold it low if your board permits it. The demo accepts authenticated wake requests while that input is low. Adapt the pins and service policy before using it on a product.

Run in `PC_Software`, replacing COM5 with your port, for example `/dev/ttyUSB0` on Linux.

```sh
cd PC_Software
python -m rs485_flasher ports
python -m rs485_flasher flash ../build/Release/serialboot_demo.bin -p COM5 --link-key ../private/link.key --key-file ../private/image.key --fw-version 1.0.0
```

Once the LED toggles, hold PA0 low and request device information. Release PA0 after the board enters service mode. Run the application again.

```sh
python -m rs485_flasher info -p COM5 --link-key ../private/link.key --wake --wait 5
python -m rs485_flasher run -p COM5 --link-key ../private/link.key
```

To distribute a package without giving the service workstation the image key, run the first command on the packaging machine and the second on the service machine. Start the second command before resetting the board.

```sh
python -m rs485_flasher pack app.hex -o app.efw --key-file ../private/image.key --fw-version 1.2.0
python -m rs485_flasher flash app.efw -p COM5 --link-key ../private/link.key --wait 10
```

For the GUI, run `python -m rs485_flasher gui`. Select the port, baud, parity, stop bits and link key. Load the image key for BIN or Intel HEX. Only the link key is needed for an EFW file. Enable **Wake app** only when the application is running and implements the listener. Use **Wait** with reset otherwise. Return to the repository root before running more CMake commands.

## UART and memory map

| Setting | Default | Other choices |
|---|---|---|
| `BL_UART_PORT` | 1, PB6 TX and PB7 RX, AF0 | 2, PA2 TX and PA3 RX, AF1 |
| `BL_BAUD` | 57600 | 1200–1000000, subject to clock and hardware |
| `BL_PARITY` | 1, even | 0 none, 2 odd |
| `BL_STOP_BITS` | 1 | 2 |
| `BL_RS485` | 1, PA12 direction | 0 for logic-level UART |
| `BL_DATA_CHUNK_MAX` | 1024 | 32–4096, multiple of eight, subject to RAM |
| `BL_BOOT_WAIT_MS` | 500 | Increase for slow links |
| `BL_STAY_TIMEOUT_MS` | 300000 | Idle timeout with a valid application |

For a different profile, use a separate build directory. Match the application and PC settings using `-b 115200 --parity N --stopbits 2` in this example.

```sh
cmake --preset Release -B build/uart2 "-DBL_EXTRA_DEFINES=BL_UART_PORT=2;BL_BAUD=115200;BL_PARITY=0;BL_STOP_BITS=2;BL_RS485=0"
cmake --build build/uart2 --target STM32G030F6Px serialboot_demo
```

Use a compatible transceiver for RS-485. For logic-level UART cross TX and RX and provide a common reference. Verify electrical levels against your board. Use one device in service mode per link. The protocol has no multidrop addressing.

| Region | Inclusive addresses | Allocation |
|---|---|---|
| Resident code | `0x08000000–0x080027FF` | 10 KiB |
| Boot number journal | `0x08002800–0x080037FF` | Two writable 2 KiB pages |
| Installation record | `0x08003800–0x08003FFF` | 2 KiB |
| Application | `0x08004000–0x08007FFF` | 16 KiB |
| Shared RAM | `0x20001FF8–0x20001FFF` | Boot number followed by reset request |

## Integrate an existing application

Link the application using [STM32G030_APP.ld](SerialBoot/STM32G030_APP.ld) or equivalent placement. Keep its vector table first, reserve the final eight bytes of RAM in both images, and verify that startup leaves VTOR at the application base. Install the application through the loader to create a valid installation record.

**Existing service command.** Copy [boot_request.h](Core/Inc/boot_request.h) alongside your CMSIS-enabled `main.h`. Authorize locally, bring outputs to a safe state, finish pending transmissions, then call `bootloader_enter()`. It resets immediately. This path does not require the listener or link key inside the app.

**Authenticated serial wake.** Put this repository under `vendor/SerialBoot`. Copy the same mailbox header into your application include directory. Point the private include directory at the folder containing `link_key.h`.

```cmake
set(BL_ROOT "${CMAKE_CURRENT_SOURCE_DIR}/vendor/SerialBoot")
add_subdirectory("${BL_ROOT}/SerialBoot" serialboot)
target_link_libraries(my_app PRIVATE serialboot_app)
target_sources(my_app PRIVATE "${BL_ROOT}/SerialBoot/example_app.c")
target_include_directories(my_app PRIVATE "${BL_ROOT}/private")
```

Implement `service_send()` with a bounded transmit timeout. Wait for the last stop bit and release the RS-485 direction pin. The [complete example](examples/stm32g030/main.c) includes this implementation. With a queued UART, substitute your own queue, clock and permission functions in this foreground loop.

```c
#include "example_app.h"

void application_loop(void)
{
    uint8_t bytes[64];
    service_init();
    for (;;) {
        size_t count = uart_read(bytes, sizeof bytes);
        if (uart_fault()) {
            service_error();
            continue;
        }
        service_rx(bytes, count, millis(), maintenance_enabled() && outputs_safe());
    }
}
```

Initialize once per boot. Do not decrypt inside the interrupt. Pass bytes in order from one source. A gap over 200 ms discards a partial wake frame. The adapter sends a 36-byte reply through your UART and resets only after an authenticated proof. See [listener contracts](SerialBoot/bl_app.h) for direct use without the adapter.

## Port the loader

Build the resident image separately. Define `BL_ROOT` as above. Supply a memory-mapped Cortex-M board implementation of every function in [bl_port.h](Core/Inc/bl_port.h). The reference [G0 adapter](Core/Src/bl_stm32g0.c) shows UART, flash, interrupt, UID, reset and jump handling.

```cmake
set(BL_KEY_DIR "${BL_ROOT}/private")
add_subdirectory("${BL_ROOT}/SerialBoot" serialboot)
target_compile_definitions(serialboot_core PUBLIC
    BL_EPOCH_ADDRESS=0x08002800UL BL_SETTINGS_ADDRESS=0x08003800UL
    BL_FLASH_PAGE_SIZE=2048 BL_APP_ADDRESS=0x08004000UL
    BL_APP_END_ADDRESS=0x08008000UL BL_RAM_START=0x20000000UL
    BL_RAM_END=0x20002000UL)
target_link_libraries(my_boot PRIVATE serialboot_core)
```

```c
#include "serialboot.h"
int main(void)
{
    bl_boot_early();
    board_init();  /* Configure timebase and UART, leaving RX IRQ off. */
    bl_boot_init();
    for (;;) bl_boot_poll();
}
```

Call `bl_receive_byte()` for each incoming byte and `bl_receive_error()` on a line fault. The foreground poll verifies frames and performs synchronous writes. The port must support early flash access on the reset clock, separately erasable pages, eight-byte writes, readback, a stable unique 12-byte ID and an unsigned millisecond clock. Adapt the linker script and both images together. Check the [public API](SerialBoot/serialboot.h) and [update engine](Core/Inc/software_update.h) before changing the layout.

## API and update sequence

The resident library manages one half-duplex link. The application listener is independent of the resident state and uses one caller-owned context per UART.

| Call | Execution context | Contract |
|---|---|---|
| `bl_boot_early()` | First call in main | Reserve the next boot number and consume the mailbox. May jump directly to a verified app. |
| `bl_boot_init()` | Foreground, once | Start CRC and input buffering, validate installed metadata, then enter the listening window. |
| `bl_receive_byte(byte)` | One RX source | Feed bytes in order. Never run flash operations here. |
| `bl_receive_error()` | RX error handler | Discard an incomplete frame after clearing the peripheral fault. |
| `bl_boot_poll()` | Foreground loop | Process a complete request, transmit a response and update timing. May block or reset. |
| `bl_app_init(ctx, key, identity)` | Application startup | Provide a persistent 32-byte link key and the 16-byte UID plus boot number. Returns false on invalid arguments. |
| `bl_app_feed(ctx, data, n, ms)` | Application foreground | Inspect an ordered chunk. True authorizes one locally permitted reset. |
| `bl_app_take_reply(ctx, out)` | After feeding data | Send all 36 bytes if true. The same reply cannot be taken twice. |
| `bl_app_reset_rx(ctx)` | Application foreground | Clear incomplete input and pending reply without renewing a used proof. |

```text
PC                     Resident loader
HELLO      ----------> read current boot number and command index
GET_INFO   ----------> report layout, limits and installed version
START      ----------> authenticate header, mark UPDATING, erase application
DATA 1..N  ----------> verify each record, program, read back, acknowledge
END        ----------> verify length, CRC and vectors, commit VALID
RUN_APP    ----------> acknowledge, reset, validate and jump
```

On an uncertain delivery, the client retries the **same encoded bytes**. After a disconnect, reconnect to query the cursor. Restart an interrupted installation from START. Use `--no-run` to leave the application installed without immediately issuing RUN_APP.

## Security

- The PC opens with a read-only HELLO. An authenticated reply gives the UID, durable boot number and next 32-bit command index. The device consumes each accepted index once. An exact retry of the latest authenticated command returns its cached reply without redoing the flash operation. Other old frames are dropped.
- [AES-SIV](https://www.rfc-editor.org/rfc/rfc5297) protects requests and replies using an independent 32-byte link key. Responses are bound to the request tag. Frame boundaries, sequence byte, timing and lengths remain visible. Regular application traffic is outside this protocol.
- [AES-CCM](https://csrc.nist.gov/pubs/sp/800/38/c/upd1/final) authenticates the image header and each record. Provisioning generates a 256-bit image key. Nonces use 11 random image bytes and a two-byte record index. Each record has an eight-byte tag. CRC-32 checks transfer and installed-image integrity.
- A valid START invalidates the prior installation and erases its slot. END checks size, CRC and vectors. Interrupted updates must restart from the beginning. There is no second slot or automatic rollback. Firmware version is informational. A key holder can reinstall an older authorized package.
- Every reset consumes an eight-byte journal slot. Rotation preserves the previous committed page. Evaluate flash endurance for the reset rate of your product. Never erase or restore older journal pages while keeping the same link key. After mass erase, rotate the link key and rebuild both images. Storage failures block authenticated updates and wake. Physical key extraction, first delivery of a delayed valid command, and denial of service are outside the replay protection.
- Version 3 requires the new resident firmware and matching host software. For remote wake, also rebuild the application listener. Preserve the journal on later installs. Never distribute emulator builds, which deliberately use known fixtures and include legacy protocol variants.

## Tests

```sh
python -m pip install -r PC_Software/requirements.txt pytest unicorn pyelftools
python -m pytest -q
```

The tests compile the demo from source. They exercise ARM instructions in Unicorn, model flash and UART behavior, and test the Python client, GUI and protocol. Check for skipped tests when the cross compiler, Tk display or emulator packages are unavailable. Validate actual power loss, reset, watchdog, transceiver timing and application startup on your own hardware before deployment.

| Symptom | Check |
|---|---|
| No response | Port, wiring, link key, service window and direction pin |
| AUTH_FAILED | Image key and integrity of the EFW package |
| Wake timeout | Running application, PA0 or local authorization, mailbox and reply callback |
| Image will not run | Vector base, RAM limits, successful END and installed CRC |
| No update after reinstall | Journal preservation, writable pages and matching firmware versions |

## License

The original SerialBoot firmware, Python flasher, examples and tests are available under the [MIT License](LICENSE). Bundled third-party components retain their [respective licenses](NOTICE.md).
