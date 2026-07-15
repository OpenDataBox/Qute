#include "postgres.h"

#include <errno.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <sys/un.h>
#include <unistd.h>

#include "access/relscan.h"
#include "access/heapam.h"
#include "access/htup_details.h"
#include "access/tableam.h"
#include "commands/explain.h"
#include "executor/executor.h"
#include "executor/nodeCustom.h"
#include "executor/spi.h"
#include "fmgr.h"
#include "lib/stringinfo.h"
#include "nodes/extensible.h"
#include "nodes/primnodes.h"
#include "optimizer/pathnode.h"
#include "optimizer/paths.h"
#include "optimizer/planner.h"
#include "optimizer/restrictinfo.h"
#include "catalog/namespace.h"
#include "catalog/pg_type_d.h"
#include "access/table.h"
#include "utils/builtins.h"
#include "utils/guc.h"
#include "utils/hsearch.h"
#include "utils/json.h"
#include "utils/lsyscache.h"
#include "utils/rel.h"

PG_MODULE_MAGIC;

static char *qdb_socket_path = NULL;
static bool qdb_enable = true;
static int qdb_timeout_ms = 30000;
static set_rel_pathlist_hook_type previous_set_rel_pathlist_hook = NULL;

typedef struct QdbScanState
{
    CustomScanState css;
    TableScanDesc scan;
    HTAB *candidate_keys;
    AttrNumber key_attnum;
    bool candidate_filter_active;
} QdbScanState;

#define QDB_MAX_KEY_TEXT 1024

typedef struct QdbCandidateKey
{
    char key[QDB_MAX_KEY_TEXT];
} QdbCandidateKey;

static Plan *qdb_plan_custom_path(PlannerInfo *, RelOptInfo *, CustomPath *, List *, List *, List *);
static Node *qdb_create_scan_state(CustomScan *);
static void qdb_begin(CustomScanState *, EState *, int);
static TupleTableSlot *qdb_exec(CustomScanState *);
static void qdb_end(CustomScanState *);
static void qdb_rescan(CustomScanState *);
static void qdb_explain_scan(CustomScanState *, List *, ExplainState *);
static TupleTableSlot *qdb_next(ScanState *);
static bool qdb_recheck(ScanState *, TupleTableSlot *);
static bool qdb_dataset_metadata(Oid, char **, char **, char **);
static char *qdb_candidate_params(CustomScanState *);
static bool qdb_load_candidate_keys(QdbScanState *, const char *);
static void qdb_try_load_candidates(QdbScanState *);
static char *qdb_call_sidecar(const char *, const char *);
static const char *qdb_scalar_type_name(Oid);

static CustomPathMethods qdb_path_methods = {
    .CustomName = "QuantumDBScan",
    .PlanCustomPath = qdb_plan_custom_path,
};

static CustomScanMethods qdb_scan_methods = {
    .CustomName = "QuantumDBScan",
    .CreateCustomScanState = qdb_create_scan_state,
};

static CustomExecMethods qdb_exec_methods = {
    .CustomName = "QuantumDBScan",
    .BeginCustomScan = qdb_begin,
    .ExecCustomScan = qdb_exec,
    .EndCustomScan = qdb_end,
    .ReScanCustomScan = qdb_rescan,
    .ExplainCustomScan = qdb_explain_scan,
};

void _PG_init(void);
void _PG_fini(void);
PG_FUNCTION_INFO_V1(qdb_rpc);

static bool
qdb_relation_registered(Oid relid)
{
    char *key_column = NULL;
    char *snapshot_version = NULL;
    char *artifact_checksum = NULL;

    return qdb_dataset_metadata(relid, &key_column, &snapshot_version, &artifact_checksum);
}

static bool
qdb_dataset_metadata(Oid relid, char **key_column, char **snapshot_version,
                     char **artifact_checksum)
{
    Oid nsp = get_namespace_oid("qdb", true);
    Oid table;
    Relation rel;
    TableScanDesc scan;
    HeapTuple tuple;
    bool found = false;

    if (!OidIsValid(nsp))
        return false;
    table = get_relname_relid("datasets", nsp);
    if (!OidIsValid(table))
        return false;
    rel = table_open(table, AccessShareLock);
    scan = table_beginscan_catalog(rel, 0, NULL);
    while ((tuple = heap_getnext(scan, ForwardScanDirection)) != NULL)
    {
        bool isnull;
        Datum value = heap_getattr(tuple, 2, RelationGetDescr(rel), &isnull);
        if (!isnull && DatumGetObjectId(value) == relid)
        {
            bool key_isnull;
            bool snapshot_isnull;
            bool checksum_isnull = true;
            Datum key = heap_getattr(tuple, 4, RelationGetDescr(rel), &key_isnull);
            Datum snapshot = heap_getattr(tuple, 7, RelationGetDescr(rel), &snapshot_isnull);
            Datum checksum = (Datum) 0;
            /* Existing databases may still have the 0.1.0 schema while the newer
             * shared library is already installed. Treat them as fallback-only until
             * ALTER EXTENSION UPDATE installs artifact_checksum. */
            if (RelationGetDescr(rel)->natts >= 9)
                checksum = heap_getattr(tuple, 9, RelationGetDescr(rel), &checksum_isnull);
            if (!key_isnull && key_column != NULL)
                *key_column = pstrdup(NameStr(*DatumGetName(key)));
            if (!snapshot_isnull && snapshot_version != NULL)
                *snapshot_version = TextDatumGetCString(snapshot);
            if (!checksum_isnull && artifact_checksum != NULL)
                *artifact_checksum = TextDatumGetCString(checksum);
            found = true;
            break;
        }
    }
    table_endscan(scan);
    table_close(rel, AccessShareLock);
    return found;
}

static void
qdb_set_rel_pathlist(PlannerInfo *root, RelOptInfo *rel, Index rti, RangeTblEntry *rte)
{
    Path *child;
    CustomPath *path;
    ListCell *cell;

    if (previous_set_rel_pathlist_hook)
        previous_set_rel_pathlist_hook(root, rel, rti, rte);
    if (!qdb_enable || rte->rtekind != RTE_RELATION || rel->reloptkind != RELOPT_BASEREL || rel->pathlist == NIL)
        return;
    if (!qdb_relation_registered(rte->relid))
        return;
    child = NULL;
    foreach(cell, rel->pathlist)
    {
        Path *candidate = lfirst_node(Path, cell);

        if (IsA(candidate, CustomPath) &&
            ((CustomPath *) candidate)->methods == &qdb_path_methods)
            return; /* already added for this relation */
        if (child == NULL || candidate->total_cost < child->total_cost)
            child = candidate;
    }
    if (child == NULL)
        return;
    path = makeNode(CustomPath);
    path->path.pathtype = T_CustomScan;
    path->path.parent = rel;
    path->path.pathtarget = rel->reltarget;
    path->path.param_info = child->param_info;
    path->path.parallel_aware = false;
    /* This path itself is never partial/parallel (parallel_workers=0).  Retaining the
     * child's safety flag prevents add_path() from discarding it as less capable than
     * an otherwise identical native path before cost comparison. */
    path->path.parallel_safe = child->parallel_safe;
    path->path.parallel_workers = 0;
    path->path.rows = child->rows;
    path->path.startup_cost = child->startup_cost;
    /* Keep the scan equivalent but marginally cheaper so add_path() does not
     * discard it as dominated by the native scan. */
    path->path.total_cost = Max(child->startup_cost, child->total_cost - 0.0001);
    path->path.pathkeys = child->pathkeys;
    path->flags = 0;
    path->custom_paths = NIL;
    path->methods = &qdb_path_methods;
    add_path(rel, &path->path);
}

static Plan *
qdb_plan_custom_path(PlannerInfo *root, RelOptInfo *rel, CustomPath *best_path,
                     List *tlist, List *clauses, List *custom_plans)
{
    CustomScan *scan = makeNode(CustomScan);
    RangeTblEntry *rte = root->simple_rte_array[rel->relid];
    char *key_column = NULL;
    char *snapshot_version = NULL;
    char *artifact_checksum = NULL;

    scan->scan.plan.targetlist = tlist;
    scan->scan.plan.qual = extract_actual_clauses(clauses, false);
    scan->scan.scanrelid = rel->relid;
    scan->custom_plans = NIL;
    if (rte != NULL && qdb_dataset_metadata(rte->relid, &key_column, &snapshot_version,
                                             &artifact_checksum) && artifact_checksum != NULL && *artifact_checksum != '\0')
        scan->custom_private = list_make3(makeString(key_column), makeString(snapshot_version),
                                          makeString(artifact_checksum));
    scan->methods = &qdb_scan_methods;
    return &scan->scan.plan;
}

static Node *
qdb_create_scan_state(CustomScan *scan)
{
    QdbScanState *state = palloc0(sizeof(QdbScanState));

    NodeSetTag(&state->css, T_CustomScanState);
    state->css.methods = &qdb_exec_methods;
    state->css.slotOps = &TTSOpsBufferHeapTuple;
    return (Node *) state;
}

static void
qdb_begin(CustomScanState *node, EState *estate, int eflags)
{
    QdbScanState *state = (QdbScanState *) node;

    if ((eflags & EXEC_FLAG_EXPLAIN_ONLY) == 0)
    {
        state->scan = table_beginscan(node->ss.ss_currentRelation,
                                      estate->es_snapshot, 0, NULL);
        qdb_try_load_candidates(state);
    }
}

static TupleTableSlot *
qdb_exec(CustomScanState *node)
{
    return ExecScan(&node->ss, qdb_next, qdb_recheck);
}

static TupleTableSlot *
qdb_next(ScanState *scan_state)
{
    QdbScanState *state = (QdbScanState *) scan_state;
    TupleTableSlot *slot = scan_state->ss_ScanTupleSlot;

    while (table_scan_getnextslot(state->scan,
                                  scan_state->ps.state->es_direction,
                                  slot))
    {
        if (!state->candidate_filter_active)
            return slot;
        else
        {
            bool isnull;
            Datum value = slot_getattr(slot, state->key_attnum, &isnull);
            Oid output;
            bool isvarlena;
            char *key;

            if (!isnull)
            {
                getTypeOutputInfo(TupleDescAttr(slot->tts_tupleDescriptor,
                                                 state->key_attnum - 1)->atttypid,
                                  &output, &isvarlena);
                key = OidOutputFunctionCall(output, value);
                if (strlen(key) < QDB_MAX_KEY_TEXT &&
                    hash_search(state->candidate_keys, key, HASH_FIND, NULL) != NULL)
                    return slot;
            }
            ExecClearTuple(slot);
        }
    }
    return NULL;
}

static bool
qdb_recheck(ScanState *scan_state, TupleTableSlot *slot)
{
    return true;
}

static void
qdb_end(CustomScanState *node)
{
    QdbScanState *state = (QdbScanState *) node;

    if (state->scan != NULL)
        table_endscan(state->scan);
}

static void
qdb_rescan(CustomScanState *node)
{
    QdbScanState *state = (QdbScanState *) node;

    if (state->scan != NULL)
        table_rescan(state->scan, NULL);
}

static void
qdb_explain_scan(CustomScanState *node, List *ancestors, ExplainState *es)
{
    QdbScanState *state = (QdbScanState *) node;

    ExplainPropertyText("Quantum DB candidate source",
                        state->candidate_filter_active ? "sidecar snapshot" : "PostgreSQL fallback",
                        es);
    if (state->candidate_filter_active)
        ExplainPropertyInteger("Quantum DB candidate keys", NULL,
                               hash_get_num_entries(state->candidate_keys), es);
}

static void
qdb_append_predicate(StringInfo params, Expr *expr, Oid relid, Index scanrelid, bool *first)
{
    OpExpr *op;
    Node *left;
    Node *right;
    Var *var;
    Const *constant;
    char *operator_name;
    char *column_name;
    Oid output;
    bool isvarlena;
    char *value;
    const char *scalar_type;

    if (!IsA(expr, OpExpr))
        return;
    op = (OpExpr *) expr;
    if (list_length(op->args) != 2)
        return;
    left = linitial(op->args);
    right = lsecond(op->args);
    if (!IsA(left, Var) || !IsA(right, Const))
        return;
    var = (Var *) left;
    constant = (Const *) right;
    if (constant->constisnull || var->varno != scanrelid || var->varlevelsup != 0 || var->varattno <= 0 ||
        var->vartype != constant->consttype)
        return;
    operator_name = get_opname(op->opno);
    scalar_type = qdb_scalar_type_name(var->vartype);
    /* This is deliberately narrower than the advisory parser.  Only built-in
     * scalar equality has an exact JSON/Python representation contract. */
    if (operator_name == NULL || strcmp(operator_name, "=") != 0 || scalar_type == NULL)
        return;
    column_name = get_attname(relid, var->varattno, false);
    getTypeOutputInfo(constant->consttype, &output, &isvarlena);
    value = OidOutputFunctionCall(output, constant->constvalue);
    if (!*first)
        appendStringInfoChar(params, ',');
    appendStringInfoString(params, "{\"column\":");
    escape_json(params, column_name);
    appendStringInfoString(params, ",\"operator\":");
    escape_json(params, operator_name);
    appendStringInfoString(params, ",\"value\":");
    /* Text preserves PostgreSQL output semantics; the sidecar coerces to the registered value type. */
    escape_json(params, value);
    appendStringInfoString(params, ",\"scalar_type\":");
    escape_json(params, scalar_type);
    appendStringInfoChar(params, '}');
    *first = false;
}

static const char *
qdb_scalar_type_name(Oid type)
{
    switch (type)
    {
        case BOOLOID: return "bool";
        case INT2OID: return "int2";
        case INT4OID: return "int4";
        case INT8OID: return "int8";
        default: return NULL;
    }
}

static char *
qdb_candidate_params(CustomScanState *node)
{
    CustomScan *plan = (CustomScan *) node->ss.ps.plan;
    Relation relation = node->ss.ss_currentRelation;
    Oid relid = RelationGetRelid(relation);
    char *namespace_name;
    char *relation_name;
    char *snapshot_version;
    char *artifact_checksum;
    StringInfoData params;
    ListCell *cell;
    bool first = true;

    if (list_length(plan->custom_private) < 3)
        return NULL;
    snapshot_version = strVal(lsecond(plan->custom_private));
    artifact_checksum = strVal(lthird(plan->custom_private));
    namespace_name = get_namespace_name(RelationGetNamespace(relation));
    relation_name = RelationGetRelationName(relation);
    if (namespace_name == NULL || relation_name == NULL)
        return NULL;
    initStringInfo(&params);
    appendStringInfoString(&params, "{\"sql\":\"SELECT 1\",\"relation\":");
    escape_json(&params, psprintf("%s.%s", namespace_name, relation_name));
    appendStringInfoString(&params, ",\"snapshot_version\":");
    escape_json(&params, snapshot_version);
    appendStringInfoString(&params, ",\"artifact_checksum\":");
    escape_json(&params, artifact_checksum);
    appendStringInfoString(&params, ",\"candidate_semantics\":\"pg_builtin_scalar_equality_v1\"");
    appendStringInfoString(&params, ",\"predicates\":[");
    foreach(cell, plan->scan.plan.qual)
        qdb_append_predicate(&params, (Expr *) lfirst(cell), relid, plan->scan.scanrelid, &first);
    if (first)
        return NULL; /* Unsupported predicates use the PostgreSQL scan unchanged. */
    appendStringInfoString(&params, "]}");
    return params.data;
}

static bool
qdb_load_candidate_keys(QdbScanState *state, const char *params)
{
    char *response;
    char *literal;
    char *query;
    int status;
    uint64 row;
    HASHCTL control;
    CustomScan *plan = (CustomScan *) state->css.ss.ps.plan;
    char *expected_snapshot;
    char *expected_checksum;

    if (list_length(plan->custom_private) < 3)
        return false;
    expected_snapshot = strVal(lsecond(plan->custom_private));
    expected_checksum = strVal(lthird(plan->custom_private));
    response = qdb_call_sidecar("candidates", params);
    status = SPI_connect();
    if (status != SPI_OK_CONNECT)
        ereport(ERROR, (errmsg("could not initialize Quantum DB candidate parser")));
    literal = quote_literal_cstr(response);
    query = psprintf(
        "SELECT jsonb_typeof(%1$s::jsonb #> '{result,candidate_keys}'), "
        "%1$s::jsonb #>> '{result,candidate_contract,complete}', "
        "%1$s::jsonb #>> '{result,candidate_contract,provenance}', "
        "%1$s::jsonb #>> '{result,candidate_contract,candidate_set}', "
        "%1$s::jsonb #>> '{result,candidate_contract,semantic_scope}', "
        "%1$s::jsonb #>> '{result,candidate_contract,snapshot_version}', "
        "%1$s::jsonb #>> '{result,candidate_contract,artifact_checksum}', "
        "%1$s::jsonb #>> '{result,requires_recheck}'",
        literal);
    status = SPI_execute(query, true, 0);
    if (status != SPI_OK_SELECT || SPI_processed != 1)
    {
        SPI_finish();
        ereport(ERROR, (errmsg("could not parse Quantum DB candidate response")));
    }
    {
        char *kind = SPI_getvalue(SPI_tuptable->vals[0], SPI_tuptable->tupdesc, 1);
        char *complete = SPI_getvalue(SPI_tuptable->vals[0], SPI_tuptable->tupdesc, 2);
        char *provenance = SPI_getvalue(SPI_tuptable->vals[0], SPI_tuptable->tupdesc, 3);
        char *candidate_set = SPI_getvalue(SPI_tuptable->vals[0], SPI_tuptable->tupdesc, 4);
        char *semantic_scope = SPI_getvalue(SPI_tuptable->vals[0], SPI_tuptable->tupdesc, 5);
        char *snapshot = SPI_getvalue(SPI_tuptable->vals[0], SPI_tuptable->tupdesc, 6);
        char *checksum = SPI_getvalue(SPI_tuptable->vals[0], SPI_tuptable->tupdesc, 7);
        char *recheck = SPI_getvalue(SPI_tuptable->vals[0], SPI_tuptable->tupdesc, 8);
        if (kind == NULL || complete == NULL || provenance == NULL || candidate_set == NULL || semantic_scope == NULL || snapshot == NULL ||
            checksum == NULL || recheck == NULL || strcmp(kind, "array") != 0 ||
            strcmp(complete, "true") != 0 || strcmp(provenance, "classical_snapshot_filter") != 0 ||
            strcmp(candidate_set, "complete_superset") != 0 || strcmp(semantic_scope, "pg_builtin_scalar_equality_v1") != 0 ||
            strcmp(snapshot, expected_snapshot) != 0 || strcmp(checksum, expected_checksum) != 0 ||
            strcmp(recheck, "true") != 0)
        {
            SPI_finish();
            return false;
        }
    }
    query = psprintf(
        "SELECT jsonb_array_elements_text((%s::jsonb #> '{result,candidate_keys}')) AS candidate_key",
        literal);
    status = SPI_execute(query, true, 0);
    if (status != SPI_OK_SELECT)
    {
        SPI_finish();
        ereport(ERROR, (errmsg("could not parse Quantum DB candidate response")));
    }
    MemSet(&control, 0, sizeof(control));
    control.keysize = QDB_MAX_KEY_TEXT;
    control.entrysize = sizeof(QdbCandidateKey);
    state->candidate_keys = hash_create("Quantum DB candidate keys", 64, &control,
                                        HASH_ELEM | HASH_STRINGS);
    for (row = 0; row < SPI_processed; row++)
    {
        HeapTuple tuple = SPI_tuptable->vals[row];
        bool isnull;
        Datum datum = SPI_getbinval(tuple, SPI_tuptable->tupdesc, 1, &isnull);
        char *key;
        if (isnull)
            continue;
        key = TextDatumGetCString(datum);
        if (!isnull && strlen(key) < QDB_MAX_KEY_TEXT)
            (void) hash_search(state->candidate_keys, key, HASH_ENTER, NULL);
    }
    SPI_finish();
    state->candidate_filter_active = true;
    return true;
}

static void
qdb_try_load_candidates(QdbScanState *state)
{
    CustomScan *plan = (CustomScan *) state->css.ss.ps.plan;
    char *key_column;
    char *params;

    if (list_length(plan->custom_private) < 3)
        return;
    key_column = strVal(linitial(plan->custom_private));
    state->key_attnum = get_attnum(RelationGetRelid(state->css.ss.ss_currentRelation), key_column);
    if (state->key_attnum == InvalidAttrNumber)
        return;
    params = qdb_candidate_params(&state->css);
    if (params == NULL)
        return;
    PG_TRY();
    {
        (void) qdb_load_candidate_keys(state, params);
    }
    PG_CATCH();
    {
        FlushErrorState();
        state->candidate_keys = NULL;
        state->candidate_filter_active = false;
    }
    PG_END_TRY();
}

static char *
qdb_call_sidecar(const char *method, const char *params)
{
    int fd;
    struct sockaddr_un address;
    StringInfoData request;
    StringInfoData response;
    char buffer[4096];
    ssize_t count;
    size_t written = 0;
    struct timeval timeout;

    fd = socket(AF_UNIX, SOCK_STREAM, 0);
    if (fd < 0)
        ereport(ERROR, (errcode(ERRCODE_CONNECTION_FAILURE), errmsg("could not create Quantum DB socket: %m")));
    timeout.tv_sec = qdb_timeout_ms / 1000;
    timeout.tv_usec = (qdb_timeout_ms % 1000) * 1000;
    if (setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &timeout, sizeof(timeout)) < 0 ||
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof(timeout)) < 0)
    {
        close(fd);
        ereport(ERROR, (errcode(ERRCODE_CONNECTION_FAILURE), errmsg("could not configure Quantum DB socket timeout: %m")));
    }
    MemSet(&address, 0, sizeof(address));
    address.sun_family = AF_UNIX;
    if (strlen(qdb_socket_path) >= sizeof(address.sun_path))
    {
        close(fd);
        ereport(ERROR, (errcode(ERRCODE_INVALID_PARAMETER_VALUE), errmsg("Quantum DB socket path is too long")));
    }
    strlcpy(address.sun_path, qdb_socket_path, sizeof(address.sun_path));
    if (connect(fd, (struct sockaddr *) &address, sizeof(address)) < 0)
    {
        close(fd);
        ereport(ERROR, (errcode(ERRCODE_CONNECTION_FAILURE), errmsg("could not connect to Quantum DB sidecar at %s: %m", qdb_socket_path)));
    }
    initStringInfo(&request);
    appendStringInfo(&request, "{\"version\":\"1.0\",\"id\":\"postgres\",\"method\":");
    escape_json(&request, method);
    appendStringInfoString(&request, ",\"params\":");
    appendStringInfoString(&request, params);
    appendStringInfoString(&request, "}\n");
    while (written < request.len)
    {
        count = write(fd, request.data + written, request.len - written);
        if (count < 0 && errno == EINTR)
            continue;
        if (count <= 0)
        {
            close(fd);
            ereport(ERROR, (errcode(ERRCODE_CONNECTION_FAILURE), errmsg("could not write to Quantum DB sidecar: %m")));
        }
        written += count;
    }
    initStringInfo(&response);
    while ((count = read(fd, buffer, sizeof(buffer))) > 0)
    {
        appendBinaryStringInfo(&response, buffer, count);
        if (response.len > 1048576)
        {
            close(fd);
            ereport(ERROR, (errcode(ERRCODE_PROGRAM_LIMIT_EXCEEDED), errmsg("Quantum DB response exceeds 1 MiB")));
        }
    }
    if (count < 0)
    {
        close(fd);
        ereport(ERROR, (errcode(ERRCODE_CONNECTION_FAILURE), errmsg("could not read from Quantum DB sidecar: %m")));
    }
    close(fd);
    return response.data;
}

Datum
qdb_rpc(PG_FUNCTION_ARGS)
{
    text *method = PG_GETARG_TEXT_PP(0);
    text *params = PG_GETARG_TEXT_PP(1);
    char *response = qdb_call_sidecar(text_to_cstring(method), text_to_cstring(params));
    PG_RETURN_TEXT_P(cstring_to_text(response));
}

void
_PG_init(void)
{
    DefineCustomStringVariable("quantum_db.socket_path", "Quantum DB sidecar Unix socket", NULL,
                               &qdb_socket_path, "/tmp/qdb.sock", PGC_SUSET, 0, NULL, NULL, NULL);
    DefineCustomBoolVariable("quantum_db.enable", "Enable Quantum DB custom scans", NULL,
                             &qdb_enable, true, PGC_USERSET, 0, NULL, NULL, NULL);
    DefineCustomIntVariable("quantum_db.timeout_ms", "Quantum DB sidecar socket timeout in milliseconds", NULL,
                            &qdb_timeout_ms, 30000, 1, 3600000, PGC_USERSET, 0, NULL, NULL, NULL);
    RegisterCustomScanMethods(&qdb_scan_methods);
    previous_set_rel_pathlist_hook = set_rel_pathlist_hook;
    set_rel_pathlist_hook = qdb_set_rel_pathlist;
}

void
_PG_fini(void)
{
    set_rel_pathlist_hook = previous_set_rel_pathlist_hook;
}
