/* "DadsFam Mail.exe": starts the app with the Python that ships inside the app folder.
   It only sets up where the app's own files are and runs app\launch.py; it opens no console. */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shellapi.h>
#include <stdlib.h>
#include <wchar.h>

__declspec(dllimport) int Py_Main(int argc, wchar_t **argv);

#define BIG 32768

static void fail(const wchar_t *msg) {
    MessageBoxW(NULL, msg, L"DadsFam Mail", MB_OK | MB_ICONERROR);
}

int WINAPI wWinMain(HINSTANCE inst, HINSTANCE prev, PWSTR cmdline, int show) {
    static wchar_t exe[BIG], dir[BIG], path[BIG], newpath[BIG], script[BIG], cert[BIG];
    (void)inst; (void)prev; (void)cmdline; (void)show;
    DWORD n = GetModuleFileNameW(NULL, exe, BIG);
    if (n == 0 || n >= BIG) { fail(L"Couldn't find where DadsFam Mail is installed."); return 1; }
    wcscpy(dir, exe);
    wchar_t *slash = wcsrchr(dir, L'\\');
    if (slash) *slash = 0;

    /* a window app usually has no console; drop console handles that don't work, so Python
       starts with no output streams instead of failing */
    static const DWORD std_ids[3] = { STD_INPUT_HANDLE, STD_OUTPUT_HANDLE, STD_ERROR_HANDLE };
    for (int i = 0; i < 3; i++) {
        HANDLE h = GetStdHandle(std_ids[i]);
        if (h != NULL && (h == INVALID_HANDLE_VALUE || GetFileType(h) == FILE_TYPE_UNKNOWN))
            SetStdHandle(std_ids[i], NULL);
    }

    /* the app's own DLLs come first */
    DWORD got = GetEnvironmentVariableW(L"PATH", path, BIG);
    if (got >= BIG) got = 0;
    path[got] = 0;
    _snwprintf(newpath, BIG - 1, L"%ls\\Library\\bin;%ls", dir, path);
    SetEnvironmentVariableW(L"PATH", newpath);
    _snwprintf(cert, BIG - 1, L"%ls\\Library\\ssl\\cacert.pem", dir);
    SetEnvironmentVariableW(L"SSL_CERT_FILE", cert);
    SetEnvironmentVariableW(L"PYTHONIOENCODING", L"utf-8");

    _snwprintf(script, BIG - 1, L"%ls\\app\\launch.py", dir);
    if (GetFileAttributesW(script) == INVALID_FILE_ATTRIBUTES) {
        fail(L"Some of DadsFam Mail's files are missing. Please install it again.");
        return 1;
    }

    int argc = 0;
    wchar_t **argv = CommandLineToArgvW(GetCommandLineW(), &argc);
    if (!argv) argc = 1;
    wchar_t **pyargv = (wchar_t **)calloc((size_t)argc + 6, sizeof(wchar_t *));
    if (!pyargv) return 1;
    int k = 0;
    pyargv[k++] = exe;
    pyargv[k++] = L"-I";
    pyargv[k++] = L"-X";
    pyargv[k++] = L"utf8";
    pyargv[k++] = script;
    for (int i = 1; i < argc; i++) pyargv[k++] = argv[i];
    pyargv[k] = NULL;
    return Py_Main(k, pyargv);
}
