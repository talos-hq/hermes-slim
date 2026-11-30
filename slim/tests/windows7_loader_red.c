/*
 * Negative fixture for Windows 7 SP1 x64. The loader must fail before
 * entry() because Kernel32 exports GetSystemTimePreciseAsFileTime starting
 * with Windows 8. No C runtime is linked, so it cannot cause the failure.
 *
 * From an x64 Visual Studio developer prompt:
 *   cl /nologo /c /GS- windows7_loader_red.c
 *   link /nologo /nodefaultlib /entry:entry /subsystem:console,6.01 ^
 *        /out:windows7-loader-red.exe windows7_loader_red.obj kernel32.lib
 */
typedef struct {
    unsigned long low;
    unsigned long high;
} FileTime;

__declspec(dllimport) void __stdcall GetSystemTimePreciseAsFileTime(FileTime *);
__declspec(dllimport) __declspec(noreturn) void __stdcall ExitProcess(unsigned int);

void entry(void)
{
    FileTime timestamp;
    GetSystemTimePreciseAsFileTime(&timestamp);
    ExitProcess((timestamp.low | timestamp.high) == 0);
}
