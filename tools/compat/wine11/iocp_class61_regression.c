/* Independent Wine regression: only this process's uniquely named pipe is used. */
typedef void *HANDLE;
typedef unsigned int DWORD;
typedef unsigned long long ULONG_PTR;
typedef unsigned short WCHAR;
typedef int BOOL;
typedef struct { ULONG_PTR status, information; } IO_STATUS_BLOCK;
typedef struct { HANDLE port; void *key; } COMPLETION_INFORMATION;
typedef struct { ULONG_PTR internal, internal_high; DWORD offset, offset_high; HANDLE event; } OVERLAPPED;
#define WIN __attribute__((ms_abi))
#define INVALID_HANDLE ((HANDLE)-1)
extern HANDLE WIN CreateNamedPipeW(const WCHAR *, DWORD, DWORD, DWORD, DWORD, DWORD, DWORD, void *);
extern HANDLE WIN CreateFileW(const WCHAR *, DWORD, DWORD, void *, DWORD, DWORD, HANDLE);
extern BOOL WIN ConnectNamedPipe(HANDLE, OVERLAPPED *);
extern HANDLE WIN CreateIoCompletionPort(HANDLE, HANDLE, ULONG_PTR, DWORD);
extern HANDLE WIN CreateEventW(void *, BOOL, BOOL, const WCHAR *);
extern BOOL WIN ReadFile(HANDLE, void *, DWORD, DWORD *, OVERLAPPED *);
extern BOOL WIN WriteFile(HANDLE, const void *, DWORD, DWORD *, OVERLAPPED *);
extern BOOL WIN GetOverlappedResult(HANDLE, OVERLAPPED *, DWORD *, BOOL);
extern BOOL WIN GetQueuedCompletionStatus(HANDLE, DWORD *, ULONG_PTR *, OVERLAPPED **, DWORD);
extern BOOL WIN CancelIoEx(HANDLE, OVERLAPPED *);
extern BOOL WIN CloseHandle(HANDLE);
extern DWORD WIN WaitForSingleObject(HANDLE, DWORD);
extern DWORD WIN NtSetInformationFile(HANDLE, IO_STATUS_BLOCK *, void *, DWORD, DWORD);
extern DWORD WIN GetCurrentProcessId(void);
extern DWORD WIN GetLastError(void);
extern HANDLE WIN GetStdHandle(DWORD);

static HANDLE pipe = INVALID_HANDLE, client = INVALID_HANDLE, port_a, port_b, event;
static OVERLAPPED operation;
static char received;
static BOOL pending;
static void out(const char *s)
{
    DWORD count = 0, written;
    while (s[count]) ++count;
    WriteFile(GetStdHandle((DWORD)-11), s, count, &written, 0);
}
static int fail(const char *stage, DWORD code)
{
    const char digits[] = "0123456789abcdef";
    char value[] = "0x00000000";
    for (int i = 0; i < 8; ++i) value[9-i] = digits[(code >> (4*i)) & 15];
    out("{\"ok\":false,\"stage\":\""); out(stage); out("\",\"code\":\""); out(value); out("\"}\n");
    return 0;
}
static DWORD associate(DWORD information_class, HANDLE port, ULONG_PTR key)
{
    IO_STATUS_BLOCK iosb = {0};
    COMPLETION_INFORMATION info = {port, (void *)key};
    return NtSetInformationFile(pipe, &iosb, &info, sizeof(info), information_class);
}
static int empty(HANDLE port, const char *stage)
{
    DWORD bytes = 0;
    ULONG_PTR key = 0;
    OVERLAPPED *completed = 0;
    if (GetQueuedCompletionStatus(port, &bytes, &key, &completed, 0)) return fail(stage, 1);
    DWORD error = GetLastError();
    return error == 258 && !completed ? 1 : fail(stage, error); /* WAIT_TIMEOUT */
}
static int transfer(char sent, HANDLE expected_port, ULONG_PTR expected_key)
{
    DWORD bytes = 0;
    ULONG_PTR key = 0;
    OVERLAPPED *completed = 0;
    operation = (OVERLAPPED){0}; operation.event = event; received = 0;
    if (ReadFile(pipe, &received, 1, &bytes, &operation)) return fail("read_not_async", 1);
    DWORD error = GetLastError();
    if (error != 997) return fail("read_pending", error); /* ERROR_IO_PENDING */
    pending = 1;
    if (!WriteFile(client, &sent, 1, &bytes, 0) || bytes != 1) return fail("write", GetLastError());
    if (WaitForSingleObject(event, 2000) != 0) return fail("read_wait", 258);
    if (!GetOverlappedResult(pipe, &operation, &bytes, 0)) return fail("read_result", GetLastError());
    pending = 0;
    if (bytes != 1 || received != sent) return fail("read_data", bytes);
    if (expected_port)
    {
        if (!GetQueuedCompletionStatus(expected_port, &bytes, &key, &completed, 2000))
            return fail("completion_wait", GetLastError());
        if (bytes != 1 || key != expected_key || completed != &operation) return fail("completion_contents", 1);
    }
    return 1;
}
int main(void)
{
    WCHAR name[] = u"\\\\.\\pipe\\dafeiyu-class61-regression-00000000";
    const char digits[] = "0123456789abcdef";
    DWORD pid = GetCurrentProcessId(), length = 0, status;
    int result = 1;
    while (name[length]) ++length;
    for (int i = 0; i < 8; ++i) name[length-1-i] = (WCHAR)digits[(pid >> (4*i)) & 15];
    pipe = CreateNamedPipeW(name, 0x40080003u, 0, 1, 4096, 4096, 0, 0);
    if (pipe == INVALID_HANDLE) { fail("create_pipe", GetLastError()); goto cleanup; }
    client = CreateFileW(name, 0xc0000000u, 0, 0, 3, 0, 0);
    if (client == INVALID_HANDLE) { fail("open_own_client", GetLastError()); goto cleanup; }
    if (!ConnectNamedPipe(pipe, 0) && GetLastError() != 535) { fail("connect", GetLastError()); goto cleanup; }
    event = CreateEventW(0, 1, 0, 0);
    port_a = CreateIoCompletionPort(INVALID_HANDLE, 0, 0, 1);
    port_b = CreateIoCompletionPort(INVALID_HANDLE, 0, 0, 1);
    if (!event || !port_a || !port_b) { fail("create_event_ports", GetLastError()); goto cleanup; }
    status = associate(30, port_a, 0xa1);
    if (status) { fail("bind_a", status); goto cleanup; }
    if (!transfer('a', port_a, 0xa1)) goto cleanup;
    /* A file handle is not a completion-port handle: rejection must preserve A. */
    status = associate(61, client, 0xdead);
    if (!status) { fail("invalid_port_accepted", status); goto cleanup; }
    if (!transfer('b', port_a, 0xa1)) goto cleanup;
    status = associate(61, 0, 0);
    if (status) { fail("detach_class61", status); goto cleanup; }
    if (!transfer('c', 0, 0) || !empty(port_a, "detached_a_not_empty") || !empty(port_b, "unused_b_not_empty")) goto cleanup;
    status = associate(30, port_b, 0xb2);
    if (status) { fail("rebind_b", status); goto cleanup; }
    if (!transfer('d', port_b, 0xb2) || !empty(port_a, "old_a_not_empty") || !empty(port_b, "extra_b_completion")) goto cleanup;
    out("{\"ok\":true,\"checks\":[\"async_a\",\"invalid_port_preserves_a\",\"detach_real_io\",\"rebind_async_b\"],\"application_pipe_opened\":false}\n");
    result = 0;
cleanup:
    if (pipe != INVALID_HANDLE)
    {
        CancelIoEx(pipe, 0);
        if (pending && event) WaitForSingleObject(event, 2000);
        CloseHandle(pipe);
    }
    if (client != INVALID_HANDLE) CloseHandle(client);
    if (port_a) CloseHandle(port_a);
    if (port_b) CloseHandle(port_b);
    if (event) CloseHandle(event);
    return result;
}
