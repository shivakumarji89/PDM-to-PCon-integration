# OCD/MDB write bridge (run under the PowerShell architecture selected by MDBService after ACE provider preflight).
# Reads a JSON batch of operations, applies them to an .mdb via ADODB, writes a JSON result.
#
# Input JSON shape:
#   { "mdb": "<path>",
#     "ops": [
#       { "op": "delete", "table": "tCOMd_Class" },
#       { "op": "delete", "table": "tCOMd_Class", "where": { "com_ClassID": 1 } },
#       { "op": "insert", "table": "tCOMd_Class", "rows": [ { "com_ClassID": 1, ... }, ... ] },
#       { "op": "update", "table": "tCOMd_Package", "set": { ... }, "where": { "com_PackageID": 1 } },
#       { "op": "query",  "sql": "SELECT ..." }
#     ] }
# Inserts may specify "identity": "<autonumber column>". That column contains
# a symbolic token, omitted from SQL; later columns can reference {"$ref": token}.
# The same connection reads @@IDENTITY immediately and returns generated_ids.
# Output JSON: { "ok": true|false, "results": [ { "op": .., "ok": .., "error": .., "rows": [...] } ] }
param(
    [Parameter(Mandatory = $true)][string]$InputPath,
    [Parameter(Mandatory = $true)][string]$OutputPath
)

$ErrorActionPreference = "Stop"

$Inv = [System.Globalization.CultureInfo]::InvariantCulture

function Format-SqlValue($v) {
    if ($null -eq $v) { return "NULL" }
    if ($v -is [bool]) { if ($v) { return "True" } else { return "False" } }
    if ($v -is [int] -or $v -is [long] -or $v -is [int16] -or $v -is [int32] -or $v -is [int64]) {
        return $v.ToString($Inv)
    }
    if ($v -is [double] -or $v -is [decimal] -or $v -is [single]) {
        return $v.ToString($Inv)
    }
    $s = [string]$v
    # An Access date literal (#YYYY-MM-DD HH:MM:SS#) is emitted as-is so it writes
    # to a DateTime column; everything else is a quoted string.
    if ($s -match '^#\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}#$') { return $s }
    $s = $s -replace "'", "''"
    return "'$s'"
}

# Generic lists, not ``@()`` + ``+=``: array ``+=`` copies the whole array on every append, which made
# large result sets and many-op batches quadratic. ``List.Add`` is amortised O(1) and serialises to the
# same JSON arrays (``[]`` / one-element / many).
$result = [ordered]@{ ok = $true; results = [System.Collections.Generic.List[object]]::new() }
$conn = $null
$rs = $null
$identities = @{}

# --- Fast keyed writes ---------------------------------------------------------------------------------
# A per-row ``conn.Execute("UPDATE ... WHERE pk = n")`` / ``INSERT`` + ``SELECT @@IDENTITY`` costs ~9-12 ms
# per row (SQL parse + plan per statement) - many minutes for a full price series. A table-direct recordset
# (adCmdTableDirect) does an index Seek + Update at ~0.2 ms and an AddNew at ~1.6 ms, inside the SAME
# transaction, with identical results (rows matched / generated AutoNumber). It is OPT-IN per operation
# (``"fast": true`` on an insert/update op; set by the price export, whose results are read back and
# verified) so other workflows keep the original SQL behaviour. Anything that does not fit
# (no single-column primary key, non-integer key, table cannot be opened table-direct) uses the original
# SQL statements below, unchanged.
$script:updateCursors = @{}   # "table|column" -> open recordset positioned by primary-key Seek, or $false

function Convert-FieldValue($v) {
    if ($null -eq $v) { return [System.DBNull]::Value }
    if ($v -is [string]) {
        if ($v.Length -eq 21 -and $v[0] -eq '#' -and $v -match '^#(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})#$') {
            return [datetime]::ParseExact($Matches[1], 'yyyy-MM-dd HH:mm:ss', $Inv)
        }
        return $v
    }
    if ($v -is [int64]) {
        if ($v -ge [int]::MinValue -and $v -le [int]::MaxValue) { return [int]$v }
        return [double]$v
    }
    return $v
}

# Assign through InvokeMember: PowerShell's COM adapter caches the variant type of ``Field.Value`` from the
# first assignment (e.g. an Int32 key), so a later string assignment to another field of the same recordset
# fails with "Specified cast is not valid". InvokeMember passes the .NET value straight to ADO.
$script:setProperty = [System.Reflection.BindingFlags]::SetProperty
function Set-FieldValue($field, $value) {
    [void][System.__ComObject].InvokeMember("Value", $script:setProperty, $null, $field, @($value))
}

function Get-UpdateCursor($connection, [string]$table, [string]$column) {
    $key = "$table|$column"
    if ($script:updateCursors.ContainsKey($key)) { return $script:updateCursors[$key] }
    $cursor = $false
    $opened = $null
    try {
        $pk = $connection.OpenSchema(28, @($null, $null, $table))   # adSchemaPrimaryKeys
        $pkCols = @(); $pkName = ""
        while (-not $pk.EOF) {
            $pkCols += [string]$pk.Fields.Item("COLUMN_NAME").Value
            $pkName = [string]$pk.Fields.Item("PK_NAME").Value
            $pk.MoveNext()
        }
        $pk.Close()
        if ($pkCols.Count -eq 1 -and $pkCols[0] -ieq $column -and $pkName) {
            $opened = New-Object -ComObject ADODB.Recordset
            $opened.Open($table, $connection, 1, 3, 512)   # adOpenKeyset, adLockOptimistic, adCmdTableDirect
            $opened.Index = $pkName
            $cursor = $opened
            $opened = $null
        }
    } catch {
        $cursor = $false
    } finally {
        if ($opened) { try { $opened.Close() } catch {} }
    }
    $script:updateCursors[$key] = $cursor
    return $cursor
}

function Close-UpdateCursors {
    foreach ($cursor in @($script:updateCursors.Values)) {
        if ($cursor) {
            try { $cursor.Close() } catch {}
            try { [System.Runtime.InteropServices.Marshal]::ReleaseComObject($cursor) | Out-Null } catch {}
        }
    }
    $script:updateCursors = @{}
}

# Stage timing, returned as a top-level "timing" object (ignored by older readers).
$timing = [ordered]@{ keyed_updates = 0; keyed_inserts = 0; sql_statements = 0; queries = 0 }
$clock = [System.Diagnostics.Stopwatch]::StartNew()
$opClock = [System.Diagnostics.Stopwatch]::new()
try {
    $payload = Get-Content -Raw -LiteralPath $InputPath | ConvertFrom-Json
    $timing.parse_ms = [int]$clock.ElapsedMilliseconds; $clock.Restart()
    $conn = New-Object -ComObject ADODB.Connection
    if (@($payload.ops | Where-Object { $_.op -notin @("query", "schema") }).Count -eq 0) {
        $conn.Mode = 1 # adModeRead: previews and verification cannot write.
    }
    $conn.Open("Provider=Microsoft.ACE.OLEDB.16.0;Data Source=$($payload.mdb);")
    $timing.open_ms = [int]$clock.ElapsedMilliseconds; $clock.Restart()
    if (@($payload.ops | Where-Object { $_.op -notin @("query", "schema") }).Count -gt 0) {
        # One transaction over tens of thousands of keyed row updates exceeds the engine's default
        # 9,500-lock-per-file limit ("File sharing lock count exceeded"), which rolls the whole batch back.
        # Raise it for this connection only (session setting; the MDB file and registry are untouched).
        try { $conn.Properties.Item("Jet OLEDB:Max Locks Per File").Value = 1000000 } catch {}
    }

    $useTx = [bool]$payload.transaction
    if ($useTx) { $conn.BeginTrans() | Out-Null }

    foreach ($op in $payload.ops) {
        $r = [ordered]@{ op = $op.op; table = $op.table; ok = $true; error = $null }
        if ($op.op -ne "update") { Close-UpdateCursors }
        $opClock.Restart()
        try {
            switch ($op.op) {
                "delete" {
                    # Optional WHERE (same shape as update); no where = clear table.
                    $whereSql = ""
                    if ($op.where) {
                        $conds = @()
                        foreach ($p in $op.where.PSObject.Properties) {
                            $conds += "[$($p.Name)] = " + (Format-SqlValue $p.Value)
                        }
                        if ($conds.Count -gt 0) { $whereSql = " WHERE " + ($conds -join " AND ") }
                    }
                    $conn.Execute("DELETE FROM [$($op.table)]$whereSql") | Out-Null
                }
                "insert" {
                    if ($op.rows -and @($op.rows).Count -gt 0) {
                        $count = 0
                        $generated = @{}
                        # One table-direct recordset per insert op (see "Fast keyed writes"); $null -> SQL path.
                        $adder = $null
                        try {
                            if (-not $op.fast) { throw "fast path not requested" }
                            $adder = New-Object -ComObject ADODB.Recordset
                            $adder.Open($op.table, $conn, 1, 3, 512)
                        } catch {
                            if ($adder) { try { $adder.Close() } catch {} }
                            $adder = $null
                        }
                        try {
                        foreach ($row in $op.rows) {
                            $cols = [System.Collections.Generic.List[string]]::new()
                            $vals = [System.Collections.Generic.List[object]]::new()
                            $token = $null
                            foreach ($p in $row.PSObject.Properties) {
                                if ($op.identity -and $p.Name -eq $op.identity) {
                                    $token = [string]$p.Value
                                    if (-not $token -or $identities.ContainsKey($token)) {
                                        throw "Missing or duplicate identity token '$token'"
                                    }
                                    continue
                                }
                                $value = $p.Value
                                # Only a JSON object can be a {"$ref": token}; probing every scalar is slow.
                                if ($value -is [System.Management.Automation.PSCustomObject] -and $value.PSObject.Properties['$ref']) {
                                    $reference = [string]$value.'$ref'
                                    if (-not $identities.ContainsKey($reference)) {
                                        throw "Unresolved identity reference '$reference'"
                                    }
                                    $value = $identities[$reference]
                                }
                                $cols.Add($p.Name)
                                $vals.Add($value)
                            }
                            if ($op.identity -and -not $token) {
                                throw "Identity column '$($op.identity)' has no token"
                            }
                            $id = $null
                            if ($adder) {
                                $adder.AddNew()
                                try {
                                    for ($c = 0; $c -lt $cols.Count; $c++) {
                                        $fieldValue = $vals[$c]
                                        if ($null -eq $fieldValue) { $fieldValue = [System.DBNull]::Value }
                                        elseif ($fieldValue -is [string]) {
                                            if ($fieldValue.Length -eq 21 -and $fieldValue[0] -eq '#') { $fieldValue = Convert-FieldValue $fieldValue }
                                        } elseif ($fieldValue -is [int64]) { $fieldValue = Convert-FieldValue $fieldValue }
                                        try { [void][System.__ComObject].InvokeMember("Value", $script:setProperty, $null, $adder.Fields.Item($cols[$c]), @($fieldValue)) }
                                        catch { throw "column '$($cols[$c])' value [$fieldValue] ($(if ($null -eq $fieldValue) {'null'} else {$fieldValue.GetType().Name})): $($_.Exception.Message)" }
                                    }
                                    $adder.Update()
                                } catch {
                                    try { $adder.CancelUpdate() } catch {}
                                    throw
                                }
                                $timing.keyed_inserts++
                                if ($op.identity) { $id = $adder.Fields.Item($op.identity).Value }
                            } else {
                                $sqlVals = foreach ($v in $vals) { Format-SqlValue $v }
                                $sqlCols = foreach ($c in $cols) { "[$c]" }
                                $sql = "INSERT INTO [$($op.table)] (" + ($sqlCols -join ",") + ") VALUES (" + ($sqlVals -join ",") + ")"
                                $conn.Execute($sql) | Out-Null
                                $timing.sql_statements++
                            }
                            if ($op.identity) {
                                if ($null -eq $id -or $id -is [System.DBNull]) {
                                    $rs = $conn.Execute("SELECT @@IDENTITY")
                                    $timing.sql_statements++
                                    $id = $rs.Fields[0].Value
                                    $rs.Close()
                                    [System.Runtime.InteropServices.Marshal]::ReleaseComObject($rs) | Out-Null
                                    $rs = $null
                                }
                                if ($null -eq $id -or $id -is [System.DBNull]) {
                                    throw "MDB returned no identity for '$token'"
                                }
                                $identities[$token] = $id
                                $generated[$token] = $id
                            }
                            $count++
                        }
                        } finally {
                            if ($adder) {
                                try { $adder.Close() } catch {}
                                try { [System.Runtime.InteropServices.Marshal]::ReleaseComObject($adder) | Out-Null } catch {}
                            }
                        }
                        $r.inserted = $count
                        $r.generated_ids = $generated
                    } else {
                        $r.inserted = 0
                    }
                }
                "update" {
                    # A SQL UPDATE (not a recordset) so several updates - dates,
                    # bools, strings - run cleanly in one transaction. Format-
                    # SqlValue emits #..# date literals, True/False and quoted text.
                    $whereProps = @()
                    if ($op.where) { $whereProps = @($op.where.PSObject.Properties) }
                    $fastDone = $false
                    if ($op.fast -and $whereProps.Count -eq 1 -and ($whereProps[0].Value -is [int] -or $whereProps[0].Value -is [int64])) {
                        $cursor = Get-UpdateCursor $conn ([string]$op.table) ([string]$whereProps[0].Name)
                        if ($cursor) {
                            try {
                                $cursor.Seek([int]$whereProps[0].Value, 1)   # adSeekFirstEQ on the primary key
                            } catch {
                                # Seek unsupported here: drop the cursor and use the SQL statement below.
                                try { $cursor.Close() } catch {}
                                $script:updateCursors["$($op.table)|$($whereProps[0].Name)"] = $false
                                $cursor = $false
                            }
                        }
                        if ($cursor) {
                            if ($cursor.EOF) {
                                $r.updated = 0   # no row matched, as the SQL UPDATE reports
                            } else {
                                try {
                                    foreach ($p in $op.set.PSObject.Properties) {
                                        Set-FieldValue $cursor.Fields.Item($p.Name) (Convert-FieldValue $p.Value)
                                    }
                                    $cursor.Update()
                                } catch {
                                    try { $cursor.CancelUpdate() } catch {}
                                    throw
                                }
                                $r.updated = 1
                            }
                            $timing.keyed_updates++
                            $fastDone = $true
                        }
                    }
                    if ($fastDone) { break }
                    $sets = @()
                    foreach ($p in $op.set.PSObject.Properties) {
                        $sets += "[$($p.Name)] = " + (Format-SqlValue $p.Value)
                    }
                    $whereSql = ""
                    if ($op.where) {
                        $conds = @()
                        foreach ($p in $op.where.PSObject.Properties) {
                            $conds += "[$($p.Name)] = " + (Format-SqlValue $p.Value)
                        }
                        if ($conds.Count -gt 0) { $whereSql = " WHERE " + ($conds -join " AND ") }
                    }
                    $sql = "UPDATE [$($op.table)] SET " + ($sets -join ", ") + $whereSql
                    # Report the rows the engine actually changed (0 = no row matched).
                    $affected = 0
                    $conn.Execute($sql, [ref]$affected) | Out-Null
                    $timing.sql_statements++
                    $r.updated = [int]$affected
                }
                "query" {
                    $timing.queries++
                    $rs = $conn.Execute($op.sql)
                    $rows = [System.Collections.Generic.List[object]]::new()
                    if ($null -ne $rs) {
                        $names = @(); for ($i = 0; $i -lt $rs.Fields.Count; $i++) { $names += $rs.Fields[$i].Name }
                        while (-not $rs.EOF) {
                            $obj = [ordered]@{}
                            for ($i = 0; $i -lt $rs.Fields.Count; $i++) {
                                $v = $rs.Fields[$i].Value
                                if ($v -is [System.DBNull]) { $v = $null }
                                $obj[$names[$i]] = $v
                            }
                            $rows.Add([pscustomobject]$obj)
                            $rs.MoveNext()
                        }
                        $rs.Close()
                        [System.Runtime.InteropServices.Marshal]::ReleaseComObject($rs) | Out-Null
                        $rs = $null
                    }
                    $r.rows = $rows
                }
                "schema" {
                    # ADO schema rowsets: Tables=20, Columns=4, Indexes=12,
                    # ForeignKeys=27, PrimaryKeys=28. These are read-only metadata calls.
                    $rs = $conn.OpenSchema([int]$op.schema_id)
                    $rows = [System.Collections.Generic.List[object]]::new()
                    if ($null -ne $rs) {
                        $names = @(); for ($i = 0; $i -lt $rs.Fields.Count; $i++) { $names += $rs.Fields[$i].Name }
                        while (-not $rs.EOF) {
                            $obj = [ordered]@{}
                            for ($i = 0; $i -lt $rs.Fields.Count; $i++) {
                                $v = $rs.Fields[$i].Value
                                if ($v -is [System.DBNull]) { $v = $null }
                                $obj[$names[$i]] = $v
                            }
                            $rows.Add([pscustomobject]$obj)
                            $rs.MoveNext()
                        }
                        $rs.Close()
                        [System.Runtime.InteropServices.Marshal]::ReleaseComObject($rs) | Out-Null
                        $rs = $null
                    }
                    $r.rows = $rows
                }
                default { throw "unknown op '$($op.op)'" }
            }
        }
        catch {
            $r.ok = $false
            $r.error = "$($_.Exception.Message)"
            $result.ok = $false
        }
        $r.ms = [int]$opClock.ElapsedMilliseconds
        $result.results.Add([pscustomobject]$r)
        if ($useTx -and -not $result.ok) { break }
    }
    $timing.ops_ms = [int]$clock.ElapsedMilliseconds; $clock.Restart()

    # Commit only if every op succeeded; otherwise roll the whole batch back so
    # an interrupted/failed run leaves the package unchanged. Keyed-update cursors are closed first.
    Close-UpdateCursors
    if ($useTx) {
        if ($result.ok) { $conn.CommitTrans() | Out-Null }
        else { $conn.RollbackTrans() | Out-Null }
    }
    $timing.commit_ms = [int]$clock.ElapsedMilliseconds; $clock.Restart()
}
catch {
    $result.ok = $false
    $result.results.Add([pscustomobject]@{ op = "connect"; ok = $false; error = "$($_.Exception.Message)" })
}
finally {
    try { Close-UpdateCursors } catch {}
    if ($rs) {
        try { $rs.Close() } catch {}
        try { [System.Runtime.InteropServices.Marshal]::ReleaseComObject($rs) | Out-Null } catch {}
        $rs = $null
    }
    if ($conn) {
        try { if ($conn.State -eq 1) { $conn.Close() } } catch {}
        try { [System.Runtime.InteropServices.Marshal]::ReleaseComObject($conn) | Out-Null } catch {}
        $conn = $null
    }
}

# Stream the response instead of ``$result | ConvertTo-Json``. In this 32-bit PowerShell 5.1 host, one
# ConvertTo-Json over a large aggregate (e.g. ~150k PropValue rows) throws OutOfMemoryException. Each op
# header is serialised on its own and ``rows`` is written one row at a time, so no whole-result JSON string
# exists. The JSON shape is unchanged: {"ok":..,"results":[{op,table,ok,error,..,"rows":[..]}]}.
# Output goes to a temp file that replaces $OutputPath only after a complete, successful write, so a
# failure can never leave a truncated file that the caller would mistake for a valid response.
$tmpOutput = "$OutputPath.partial"
$writer = $null
try {
    if (Test-Path -LiteralPath $tmpOutput) { Remove-Item -LiteralPath $tmpOutput -Force }
    # UTF-8 with BOM, as before ([Text.Encoding]::UTF8); the Python reader uses utf-8-sig.
    $writer = New-Object System.IO.StreamWriter($tmpOutput, $false, (New-Object System.Text.UTF8Encoding($true)))
    $writer.Write('{"ok":' + $(if ($result.ok) { 'true' } else { 'false' }) + ',"results":[')
    $firstItem = $true
    foreach ($item in $result.results) {
        if (-not $firstItem) { $writer.Write(',') }
        $firstItem = $false
        $hasRows = $null -ne $item.PSObject.Properties['rows']
        $head = [ordered]@{}
        foreach ($p in $item.PSObject.Properties) {
            if ($p.Name -ne 'rows') { $head[$p.Name] = $p.Value }
        }
        $headJson = ([pscustomobject]$head) | ConvertTo-Json -Compress -Depth 8
        if (-not $hasRows) {
            $writer.Write($headJson)
            continue
        }
        # headJson is a complete object ("{...}"); reopen it and append the rows array.
        $writer.Write($headJson.Substring(0, $headJson.Length - 1))
        $writer.Write(',"rows":[')
        $firstRow = $true
        foreach ($row in $item.rows) {
            if (-not $firstRow) { $writer.Write(',') }
            $firstRow = $false
            $writer.Write(($row | ConvertTo-Json -Compress -Depth 8))
        }
        $writer.Write(']}')
        $item.rows = $null  # release this table's rows before serialising the next one
    }
    $writer.Write('],"timing":' + ($timing | ConvertTo-Json -Compress) + '}')
    $writer.Flush()
    $writer.Dispose()
    $writer = $null
    if (Test-Path -LiteralPath $OutputPath) { Remove-Item -LiteralPath $OutputPath -Force }
    [System.IO.File]::Move($tmpOutput, $OutputPath)
}
catch {
    if ($writer) { try { $writer.Dispose() } catch {} ; $writer = $null }
    try { if (Test-Path -LiteralPath $tmpOutput) { Remove-Item -LiteralPath $tmpOutput -Force } } catch {}
    # No output file is left behind; the caller reports stderr as the bridge error.
    [Console]::Error.WriteLine("mdb_bridge: failed to write response: $($_.Exception.Message)")
    exit 1
}
