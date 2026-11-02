/* Part of dafeiyu-ai-vtuber; see ../../LICENSE (GPL-3.0). */
/* Fixed local MainIPC transport. Python validates the operation before launch. */
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <stdint.h>
typedef void *HANDLE;
typedef unsigned int DWORD;
typedef int BOOL;
typedef unsigned short WCHAR;
typedef struct { uint64_t Internal, InternalHigh; DWORD Offset, OffsetHigh; HANDLE hEvent; } OVERLAPPED;
#define WIN __attribute__((ms_abi))
extern HANDLE WIN CreateFileW(const WCHAR *,DWORD,DWORD,void *,DWORD,DWORD,HANDLE);
extern HANDLE WIN CreateEventW(void *,BOOL,BOOL,const WCHAR *);
extern BOOL WIN ReadFile(HANDLE,void *,DWORD,DWORD *,OVERLAPPED *);
extern BOOL WIN WriteFile(HANDLE,const void *,DWORD,DWORD *,OVERLAPPED *);
extern DWORD WIN GetLastError(void);
extern DWORD WIN WaitForSingleObject(HANDLE,DWORD);
extern BOOL WIN GetOverlappedResult(HANDLE,OVERLAPPED *,DWORD *,BOOL);
extern BOOL WIN CancelIoEx(HANDLE,OVERLAPPED *);
extern BOOL WIN CloseHandle(HANDLE);
extern uint64_t WIN GetTickCount64(void);
#define INPUT_LIMIT 16384
#define RESPONSE_LIMIT 262144
static const char prefix[]="#socketWrite";
static char request[INPUT_LIMIT+32], response[RESPONSE_LIMIT+1];
static OVERLAPPED writer, reader;
static HANDLE pipe_handle=(HANDLE)-1;

/* Complete top-level JSON object, respecting strings and nested arrays. */
static int object_end(const char *s,size_t n) {
    int depth=0, quoted=0, escaped=0;
    if (!n || s[0]!='{') return -1;
    for (size_t i=0;i<n;i++) {
        unsigned char c=(unsigned char)s[i];
        if (quoted) { if(escaped) escaped=0; else if(c=='\\') escaped=1; else if(c=='"') quoted=0; continue; }
        if(c=='"') quoted=1;
        else if(c=='{' || c=='[') depth++;
        else if(c=='}' || c==']') { if(--depth==0) return (int)i+1; if(depth<0) return -1; }
    }
    return 0;
}
static int fail(const char *stage,DWORD code) {
    printf("{\"ok\":false,\"stage\":\"%s\",\"win32_error\":%u}\n",stage,code);
    return 1;
}
static BOOL finish(OVERLAPPED *op,BOOL immediate,DWORD *count,uint64_t deadline,DWORD *error) {
    if(!immediate) {
        DWORD code=GetLastError();
        if(code!=997) { *error=code; return 0; }
        uint64_t now=GetTickCount64();
        DWORD left=now<deadline ? (DWORD)(deadline-now) : 0;
        DWORD waited=WaitForSingleObject(op->hEvent,left);
        if(waited!=0) { CancelIoEx(pipe_handle,op); *error=waited==258 ? 1460 : GetLastError(); return 0; }
    }
    if(!GetOverlappedResult(pipe_handle,op,count,0)) { *error=GetLastError(); return 0; }
    return 1;
}
int main(int argc,char **argv) {
    unsigned timeout=argc==2 ? (unsigned)strtoul(argv[1],0,10) : 10000;
    if(timeout<500 || timeout>30000) return fail("timeout_argument",87);
    size_t n=fread(request+sizeof(prefix)-1,1,INPUT_LIMIT+1,stdin);
    if(ferror(stdin) || n>INPUT_LIMIT || !n) return fail("stdin_limit",87);
    char *json=request+sizeof(prefix)-1;
    while(n && (json[n-1]=='\n'||json[n-1]=='\r'||json[n-1]==' '||json[n-1]=='\t')) n--;
    json[n]=0;
    if(object_end(json,n)!=(int)n) return fail("stdin_frame",87);
    const char *id=strstr(json,"\"callId\":\"");
    if(!id || strlen(id)<48) return fail("call_id",87);
    id+=10;
    if(id[36]!='"') return fail("call_id",87);
    char needle[49]; snprintf(needle,sizeof(needle),"\"callId\":\"%.36s\"",id);
    if(!strstr(json,"\"type\":\"invoke\"") ||
       !strstr(json,"\"channel\":\"MEDIASDK_CALL_FROM_RENDERER_ASYNC\"")) return fail("channel",87);
    memcpy(request,prefix,sizeof(prefix)-1);
    const WCHAR path[]=u"\\\\.\\pipe\\mate-mediasdk-pipe";
    DWORD error=0,count=0; int result=1;
    uint64_t deadline=GetTickCount64()+timeout;
    pipe_handle=CreateFileW(path,0xc0000000u,0,0,3,0x40000000u,0);
    if(pipe_handle==(HANDLE)-1) return fail("open_pipe",GetLastError());
    writer.hEvent=CreateEventW(0,1,0,0); reader.hEvent=CreateEventW(0,1,0,0);
    if(!writer.hEvent || !reader.hEvent) { error=GetLastError(); fail("create_event",error); goto cleanup; }
    if(!finish(&writer,WriteFile(pipe_handle,request,(DWORD)(n+sizeof(prefix)-1),0,&writer),&count,deadline,&error)) {
        fail("write_request",error); goto cleanup;
    }
    if(count!=n+sizeof(prefix)-1) { fail("short_write",299); goto cleanup; }
    size_t used=0,total=0;
    for(;;) {
        if(used==RESPONSE_LIMIT || total>RESPONSE_LIMIT*4) { fail("response_limit",234); break; }
        if(!finish(&reader,ReadFile(pipe_handle,response+used,(DWORD)(RESPONSE_LIMIT-used),0,&reader),&count,deadline,&error)) {
            fail("read_response",error); break;
        }
        if(!count) { fail("pipe_closed",109); break; }
        used+=count; total+=count; response[used]=0;
        for(;;) {
            if(used<sizeof(prefix)-1) break;
            if(memcmp(response,prefix,sizeof(prefix)-1)) { fail("response_prefix",13); goto cleanup; }
            size_t offset=sizeof(prefix)-1;
            int end=object_end(response+offset,used-offset);
            if(end<0) { fail("response_frame",13); goto cleanup; }
            if(!end) break;
            size_t consumed=offset+(size_t)end;
            char saved=response[consumed]; response[consumed]=0;
            if(strstr(response+offset,needle) && strstr(response+offset,"\"type\":\"invoke-res\"")) {
                fwrite(response+offset,1,(size_t)end,stdout); putchar('\n'); result=0; goto cleanup;
            }
            response[consumed]=saved;
            memmove(response,response+consumed,used-consumed); used-=consumed; response[used]=0;
            if(!used) break;
        }
    }
cleanup:
    if(pipe_handle!=(HANDLE)-1) { CancelIoEx(pipe_handle,0); CloseHandle(pipe_handle); }
    if(writer.hEvent) CloseHandle(writer.hEvent);
    if(reader.hEvent) CloseHandle(reader.hEvent);
    return result;
}
