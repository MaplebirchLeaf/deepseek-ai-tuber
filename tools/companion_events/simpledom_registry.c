/* GPL-3.0-only. Fixed-scope Wine SimpleDOM compatibility dependency.
 * No arbitrary registry paths, downloads, target patching or self-registration.
 */
#include <windows.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include "simpledom_expected.h"
static const WCHAR *parents[]={
    u"Software\\Classes\\Interface\\{1814ceeb-49e2-407f-af99-fa755a7d2607}",
    u"Software\\Classes\\CLSID\\{1814ceeb-49e2-407f-af99-fa755a7d2607}"};
static const WCHAR *children[]={u"ProxyStubClsid32",u"InprocServer32"};
static const WCHAR marker_name[]=u"DeepSeekAITuberSimpleDOM";
static const WCHAR marker[]=EXPECTED_OWNER_MARKER;
static const WCHAR guid[]=u"{1814ceeb-49e2-407f-af99-fa755a7d2607}";
static const WCHAR dll[]=EXPECTED_PROXY_DLL;
static const WCHAR threading[]=u"Both";
static int same(const WCHAR *a,const WCHAR *b) { return !lstrcmpW(a,b); }
static int read_exact(HKEY key,const WCHAR *name,const WCHAR *expected) {
    WCHAR value[512]={0};DWORD size=sizeof value,type=0;
    LONG result=RegQueryValueExW(key,name,NULL,&type,(BYTE *)value,&size);
    DWORD wanted=((DWORD)lstrlenW(expected)+1)*sizeof(WCHAR);
    int match=result==ERROR_SUCCESS&&type==REG_SZ&&size==wanted&&same(value,expected);
    SecureZeroMemory(value,sizeof value);return match;
}
static int key_info(HKEY key,DWORD *subkeys,DWORD *values) {
    return RegQueryInfoKeyW(key,NULL,NULL,NULL,subkeys,NULL,NULL,values,NULL,NULL,NULL,NULL)==ERROR_SUCCESS;
}
/* Full fixed shape, or our own marked partial install. No foreign values or
 * child keys may be removed by uninstall, even after a failed install. */
static int shape(unsigned index,int *present) {
    HKEY parent=NULL,child=NULL;DWORD subkeys=0,values=0;
    LONG result=RegOpenKeyExW(HKEY_LOCAL_MACHINE,parents[index],0,KEY_READ,&parent);
    *present=result==ERROR_SUCCESS;
    if(result==ERROR_FILE_NOT_FOUND)return 1;
    if(result!=ERROR_SUCCESS)return 0;
    int valid=key_info(parent,&subkeys,&values)&&values==1&&subkeys<=1
        &&read_exact(parent,marker_name,marker);
    if(valid&&subkeys) {
        WCHAR name[128];DWORD length=128;
        valid=RegEnumKeyExW(parent,0,name,&length,NULL,NULL,NULL,NULL)==ERROR_SUCCESS
            &&!lstrcmpiW(name,children[index])
            &&RegOpenKeyExW(parent,children[index],0,KEY_READ,&child)==ERROR_SUCCESS;
        if(valid)valid=key_info(child,&subkeys,&values)&&!subkeys&&values<=(index?2u:1u);
        for(DWORD i=0;valid&&i<values;i++) {
            WCHAR value_name[128];DWORD length=128;
            valid=RegEnumValueW(child,i,value_name,&length,NULL,NULL,NULL,NULL)==ERROR_SUCCESS;
            if(valid&&!length)valid=read_exact(child,u"",index?dll:guid);
            else if(valid&&index&&!lstrcmpiW(value_name,u"ThreadingModel"))valid=read_exact(child,u"ThreadingModel",threading);
            else valid=0;
        }
    }
    if(child)RegCloseKey(child);
    RegCloseKey(parent);return valid;
}
static LONG write_string(HKEY key,const WCHAR *name,const WCHAR *value) {
    return RegSetValueExW(key,name,0,REG_SZ,(const BYTE *)value,((DWORD)lstrlenW(value)+1)*sizeof(WCHAR));
}
static int absent(unsigned index) {
    HKEY key=NULL;LONG result=RegOpenKeyExW(HKEY_LOCAL_MACHINE,parents[index],0,KEY_READ,&key);
    if(key)RegCloseKey(key);
    return result==ERROR_FILE_NOT_FOUND;
}
static int complete(unsigned index) {
    int present=0;HKEY parent=NULL,child=NULL;DWORD subkeys=0,values=0;
    if(!shape(index,&present)||!present)return 0;
    int valid=RegOpenKeyExW(HKEY_LOCAL_MACHINE,parents[index],0,KEY_READ,&parent)==ERROR_SUCCESS
        &&RegOpenKeyExW(parent,children[index],0,KEY_READ,&child)==ERROR_SUCCESS
        &&key_info(child,&subkeys,&values)&&!subkeys&&values==(index?2u:1u);
    if(child)RegCloseKey(child);
    if(parent)RegCloseKey(parent);
    return valid;
}
static int install(void) {
    if(complete(0)&&complete(1))return 0;
    if(!absent(0)||!absent(1))return 10;
    for(unsigned i=0;i<2;i++) {
        HKEY parent=NULL,child=NULL;DWORD disposition=0;
        LONG result=RegCreateKeyExW(HKEY_LOCAL_MACHINE,parents[i],0,NULL,0,KEY_READ|KEY_WRITE,NULL,&parent,&disposition);
        if(result!=ERROR_SUCCESS)return 20+(int)i;
        if(disposition!=REG_CREATED_NEW_KEY){RegCloseKey(parent);return 30+(int)i;}
        result=write_string(parent,marker_name,marker);
        if(result==ERROR_SUCCESS)result=RegCreateKeyExW(parent,children[i],0,NULL,0,KEY_READ|KEY_WRITE,NULL,&child,&disposition);
        if(result==ERROR_SUCCESS&&disposition!=REG_CREATED_NEW_KEY)result=ERROR_ALREADY_EXISTS;
        if(result==ERROR_SUCCESS)result=write_string(child,u"",i?dll:guid);
        if(result==ERROR_SUCCESS&&i)result=write_string(child,u"ThreadingModel",threading);
        if(child)RegCloseKey(child);
        RegCloseKey(parent);
        if(result!=ERROR_SUCCESS)return 40+(int)i;
    }
    return complete(0)&&complete(1)?0:50;
}
static int uninstall(void) {
    int present[2]={0};
    if(!shape(0,&present[0])||!shape(1,&present[1]))return 60;
    for(unsigned i=0;i<2;i++)if(present[i]) {
        int current=0;if(!shape(i,&current)||!current)return 61;
        HKEY parent=NULL,child=NULL;
        if(RegOpenKeyExW(HKEY_LOCAL_MACHINE,parents[i],0,KEY_READ|KEY_WRITE,&parent)!=ERROR_SUCCESS)return 62;
        LONG result=RegOpenKeyExW(parent,children[i],0,KEY_READ|KEY_WRITE,&child);
        if(result==ERROR_SUCCESS) {
            result=RegDeleteValueW(child,u"");
            if(result==ERROR_FILE_NOT_FOUND)result=ERROR_SUCCESS;
            if(result==ERROR_SUCCESS&&i) {
                result=RegDeleteValueW(child,u"ThreadingModel");
                if(result==ERROR_FILE_NOT_FOUND)result=ERROR_SUCCESS;
            }
            DWORD subkeys=0,values=0;
            if(result==ERROR_SUCCESS&&(!key_info(child,&subkeys,&values)||subkeys||values))result=ERROR_INVALID_DATA;
            RegCloseKey(child);child=NULL;
            if(result==ERROR_SUCCESS)result=RegDeleteKeyW(parent,children[i]);
        } else if(result==ERROR_FILE_NOT_FOUND)result=ERROR_SUCCESS;
        if(result==ERROR_SUCCESS)result=RegDeleteValueW(parent,marker_name);
        DWORD subkeys=0,values=0;
        if(result==ERROR_SUCCESS&&(!key_info(parent,&subkeys,&values)||subkeys||values))result=ERROR_INVALID_DATA;
        RegCloseKey(parent);
        if(result==ERROR_SUCCESS)result=RegDeleteKeyW(HKEY_LOCAL_MACHINE,parents[i]);
        if(result!=ERROR_SUCCESS)return 63+(int)i;
    }
    return absent(0)&&absent(1)?0:65;
}
int main(int argc,char **argv) {
    const char *prefix=getenv("WINEPREFIX");
    if(!prefix||strcmp(prefix,EXPECTED_PREFIX)||argc!=2)return 2;
    int result=2;
    if(!strcmp(argv[1],"install"))result=install();
    else if(!strcmp(argv[1],"uninstall"))result=uninstall();
    else if(!strcmp(argv[1],"status")) {
        int p[2]={0};int safe=shape(0,&p[0])&&shape(1,&p[1]);
        int installed=safe&&p[0]&&p[1]&&complete(0)&&complete(1);
        printf("{\"safe\":%s,\"present\":[%s,%s],\"installed\":%s}\n",safe?"true":"false",
            p[0]?"true":"false",p[1]?"true":"false",installed?"true":"false");
        return safe?0:2;
    }
    printf("{\"result\":%d}\n",result);return result?2:0;
}
