"""STM32 RS-485 Flasher: PC software of the RS-485 bootloader.

The package is the Python replacement of the C# program *RemoteStm32Flasher*.
It talks to the bootloader in ``Core/`` of this repository and can

* show the information block of a device (``info``),
* send a firmware image, AES-CCM encrypted or plain (``flash``),
* encrypt a firmware image into a package file that can be handed to people
  who must not know the key (``pack``),
* create an AES key together with the matching ``aes_key.h`` (``keygen``).

Modules
-------
``protocol``   frame format, commands and status codes of the serial protocol
``crypto``     AES key handling and AES-CCM sealing of the image records
``firmware``   loading of ``.bin`` / ``.hex`` files and the update package
``transport``  serial port access
``flasher``    the bootloader client that runs a complete update
``cli``        command line interface
``gui``        graphical user interface (Tkinter)
"""

__version__ = "3.0.0"

__all__ = ["__version__"]
