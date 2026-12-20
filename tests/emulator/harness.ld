/*
 * Linker script of the library image used by the unit tests of the C
 * libraries (tests/emulator/harness.py). There is no startup code and no
 * vector table: the test harness calls the functions directly.
 */

ENTRY(aes_init)

MEMORY
{
  ROM (rx)  : ORIGIN = 0x08000000, LENGTH = 60K
  RAM (rwx) : ORIGIN = 0x20000000, LENGTH = 16K
}

SECTIONS
{
  .text :
  {
    *(.text*)
    *(.rodata*)
    . = ALIGN(4);
  } > ROM

  /* Loaded directly at its run address: nothing copies it at start-up */
  .data :
  {
    *(.data*)
    . = ALIGN(4);
  } > RAM

  .bss (NOLOAD) :
  {
    *(.bss*)
    *(COMMON)
    . = ALIGN(4);
    _end = .;
  } > RAM

  /DISCARD/ :
  {
    *(.ARM.exidx*)
    *(.ARM.extab*)
    *(.comment)
  }
}
