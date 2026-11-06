/* SPDX-License-Identifier: GPL-3.0-only
 * Read only the original public sender anchor's data-uid. No tree search,
 * script evaluation, input or raw-attribute serialization is provided.
 *
 * ABI references (declarations only, original implementation below):
 * Chromium 136.0.7103.59 third_party/isimpledom/ISimpleDOMNode.idl and
 * ui/accessibility/platform/browser_accessibility_com_win.cc. That release
 * returns S_FALSE for attributesForNames, so use a bounded attributes query
 * on one already selected sender anchor, and discard every other attribute.
 */
#ifndef VISIBLE_VIEWER_UID_H
#define VISIBLE_VIEWER_UID_H

/* Exact unsigned decimal, without floating-point conversion or nickname use.
 * Canonicalize leading zeroes exactly as the existing public IM projector. */
static int visible_uid_decimal(const unsigned short *value, unsigned length, char output[21]) {
    unsigned first=0;
    output[0]=0;
    if (!value || !length || length>20) return 0;
    for (unsigned i=0; i<length; i++) if (value[i]<'0' || value[i]>'9') return 0;
    while (first<length && value[first]=='0') first++;
    if (first==length) return 0;
    for (unsigned i=first; i<length; i++) output[i-first]=(char)value[i];
    output[length-first]=0;
    return 1;
}

#ifndef VISIBLE_UID_POLICY_TEST
/* ISimpleDOMNode inherits directly from IUnknown. Only this ABI prefix is
 * needed; the helper never calls navigation, computed style or innerHTML. */
typedef struct VisibleDomNode VisibleDomNode;
struct VisibleDomVtbl {
    HRESULT (STDMETHODCALLTYPE *QueryInterface)(VisibleDomNode *, REFIID, void **);
    ULONG (STDMETHODCALLTYPE *AddRef)(VisibleDomNode *);
    ULONG (STDMETHODCALLTYPE *Release)(VisibleDomNode *);
    HRESULT (STDMETHODCALLTYPE *get_nodeInfo)(VisibleDomNode *, BSTR *, SHORT *, BSTR *, UINT *, UINT *, USHORT *);
    HRESULT (STDMETHODCALLTYPE *get_attributes)(VisibleDomNode *, USHORT, BSTR *, SHORT *, BSTR *, USHORT *);
};
struct VisibleDomNode { const struct VisibleDomVtbl *lpVtbl; };
static const IID VISIBLE_DOM_NODE = {0x1814ceeb,0x49e2,0x407f,{0xaf,0x99,0xfa,0x75,0x5a,0x7d,0x26,0x07}};

static void visible_uid_free(BSTR value) {
    if (value) {
        SecureZeroMemory(value,SysStringLen(value)*sizeof(WCHAR));
        SysFreeString(value);
    }
}

/* Capability count only. A verified empty public pane can prove that this
 * optional interface marshals across Wine without reading any DOM values. */
static int visible_dom_interface_status(IAccessible *pane, HRESULT *query_status, HRESULT *service_status) {
    IServiceProvider *service=NULL;
    VisibleDomNode *dom=NULL;
    HRESULT queried=E_FAIL,provided=E_FAIL;
    if (pane) queried=IAccessible_QueryInterface(pane,&SERVICE,(void **)&service);
    if (SUCCEEDED(queried) && service)
        provided=IServiceProvider_QueryService(service,&ACC,&VISIBLE_DOM_NODE,(void **)&dom);
    int supported=SUCCEEDED(queried) && SUCCEEDED(provided) && dom;
    if (query_status) *query_status=queried;
    if (service_status) *service_status=provided;
    if (dom) dom->lpVtbl->Release(dom);
    if (service) IServiceProvider_Release(service);
    return supported;
}
static inline int visible_dom_interface_supported(IAccessible *pane) {
    return visible_dom_interface_status(pane,NULL,NULL);
}

/* The caller passes only the already verified visible immediate parent of a
 * nick-name node in a typed public row; it rechecks the owned target before
 * and after this call. The helper never searches for a candidate parent. */
/* Fixed outcome code only: 0 success, 1 interface, 2 node-info, 3 not an
 * anchor, 4 attributes incomplete, 5 UID absent, 6 UID invalid/ambiguous. */
static unsigned visible_uid_last_failure;
static int visible_viewer_uid(IAccessible *anchor, char output[21]) {
    IServiceProvider *service=NULL;
    VisibleDomNode *dom=NULL;
    BSTR tag=NULL,value=NULL,names[32]={0},values[32]={0};
    SHORT ns=0,namespaces[32]={0};
    UINT children=0,unique=0;
    USHORT type=0,count=0;
    int valid=0,found=0;
    output[0]=0;
    visible_uid_last_failure=1;
    if (!anchor || FAILED(IAccessible_QueryInterface(anchor,&SERVICE,(void **)&service)) || !service
        || FAILED(IServiceProvider_QueryService(service,&ACC,&VISIBLE_DOM_NODE,(void **)&dom)) || !dom) goto done;
    visible_uid_last_failure=2;
    if (dom->lpVtbl->get_nodeInfo(dom,&tag,&ns,&value,&children,&unique,&type)!=S_OK) goto done;
    visible_uid_last_failure=3;
    if (!tag || SysStringLen(tag)!=1 || tag[0]!='a' || ns || type!=1) goto done;
    /* At the bound, completeness is unknown. Missing/unsupported metadata
     * removes identity only; it never manufactures one from the row's text. */
    visible_uid_last_failure=4;
    if (dom->lpVtbl->get_attributes(dom,32,names,namespaces,values,&count)!=S_OK || count>=32) goto done;
    visible_uid_last_failure=5;
    for (unsigned i=0; i<count; i++) {
        static const WCHAR field[]=u"data-uid";
        if (!names[i] || SysStringLen(names[i])!=8 || memcmp(names[i],field,8*sizeof(WCHAR))) continue;
        visible_uid_last_failure=6;
        if (found++ || namespaces[i] || !values[i]
            || !visible_uid_decimal((const unsigned short *)values[i],SysStringLen(values[i]),output)) goto done;
    }
    valid=found==1;
    if (valid)visible_uid_last_failure=0;
done:
    visible_uid_free(tag); visible_uid_free(value);
    for (unsigned i=0; i<32; i++) { visible_uid_free(names[i]); visible_uid_free(values[i]); }
    if (dom) dom->lpVtbl->Release(dom);
    if (service) IServiceProvider_Release(service);
    if (!valid) SecureZeroMemory(output,21);
    return valid;
}
#endif
#endif
