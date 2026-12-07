param(
    [Parameter(Mandatory)] [string] $Path,
    [string] $Clang = 'clang',
    [switch] $Effects
)

$ErrorActionPreference = 'Stop'

function Unsupported {
    'unsupported'
    exit 2
}

function Get-ChildNode($Node, [string] $Kind) {
    if ($Node.inner.Count -eq 1 -and $Node.inner[0].kind -ceq $Kind) {
        $Node.inner[0]
    }
}

function Get-ValueNode($Node) {
    if ($Node.kind -ceq 'ImplicitCastExpr' -and
        $Node.castKind -ceq 'LValueToRValue' -and $Node.inner.Count -eq 1) {
        $Node.inner[0]
    }
}

function Get-LocalName($Node, $Locals) {
    $ref = Get-ValueNode $Node
    if ($ref.kind -ceq 'DeclRefExpr' -and $ref.referencedDecl.kind -ceq 'VarDecl') {
        $Locals[$ref.referencedDecl.id]
    }
}

function Get-ReadPointer($Node, $Pointers) {
    $deref = Get-ValueNode $Node
    if ($deref.kind -ceq 'UnaryOperator' -and $deref.opcode -ceq '*' -and
        $deref.inner.Count -eq 1) {
        Get-LocalName $deref.inner[0] $Pointers
    }
}

function Get-FreePointer($Node, $Pointers) {
    if ($Node.kind -ceq 'CXXDeleteExpr' -and !$Node.isArray -and $Node.inner.Count -eq 1) {
        Get-LocalName $Node.inner[0] $Pointers
    }
}

function Test-ArgumentCountGuard($Node, $ArgCount) {
    if (!$ArgCount -or $Node.kind -cne 'BinaryOperator' -or $Node.opcode -cne '>' -or
        $Node.inner.Count -ne 2 -or $Node.inner[1].kind -cne 'IntegerLiteral') {
        return $false
    }
    $ref = Get-ValueNode $Node.inner[0]
    return $ref.kind -ceq 'DeclRefExpr' -and $ref.referencedDecl.id -ceq $ArgCount.id
}

$source = [IO.File]::ReadAllText((Resolve-Path -LiteralPath $Path).Path)
# Keep stdin encoding unambiguous and exclude preprocessing and line splices.
if ($source -cmatch '[^\x09\x0a\x0d\x20-\x7e]|[#\\]|\?\?') { Unsupported }

$compiler = (Get-Command $Clang -CommandType Application -TotalCount 1).Source
$json = $source | & $compiler --driver-mode=g++ -std=c++17 -fsyntax-only -Xclang -ast-dump=json -x c++ -
if ($LASTEXITCODE -ne 0) { Unsupported }
$ast = ($json -join "`n") | ConvertFrom-Json
$decls = @($ast.inner | Where-Object { -not $_.isImplicit })
$mains = @($decls | Where-Object { $_.name -ceq 'main' })
if ($mains.Count -ne 1 -or (!$Effects -and $decls.Count -ne 1)) { Unsupported }
$main = $mains[0]
if ($main.kind -cne 'FunctionDecl' -or $main.name -cne 'main') { Unsupported }
$callees = @{}
$seenNames = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
foreach ($decl in $decls) {
    if ($decl.id -ceq $main.id) { continue }
    if ($decl.kind -cne 'FunctionDecl' -or $decl.type.qualType -cne 'void (int *)' -or
        $decl.storageClass -ceq 'static' -or $decl.name -cnotmatch '^[A-Za-z_][A-Za-z_0-9]*$' -or
        !(Get-ChildNode $decl 'ParmVarDecl') -or !$seenNames.Add($decl.name)) { Unsupported }
    $callees[$decl.id] = $decl.name
}
$argCount = $null
if ($main.type.qualType -ceq 'int ()') {
    $body = Get-ChildNode $main 'CompoundStmt'
} elseif ($main.type.qualType -ceq 'int (int, char **)' -and $main.inner.Count -eq 3 -and
          $main.inner[0].kind -ceq 'ParmVarDecl' -and $main.inner[1].kind -ceq 'ParmVarDecl') {
    $argCount = $main.inner[0]
    $body = $main.inner[2]
} else { Unsupported }
if ($body.kind -cne 'CompoundStmt' -or $body.inner.Count -eq 0) { Unsupported }

$pointers = @{}
$values = @{}
$ir = [System.Collections.Generic.List[string]]::new()
$conditionalFree = -1
$statements = @($body.inner)
for ($i = 0; $i -lt $statements.Count; $i++) {
    $statement = $statements[$i]
    if ($statement.kind -ceq 'DeclStmt') {
        $var = Get-ChildNode $statement 'VarDecl'
        if (!$var -or $var.storageClass -or $var.tls -or $var.inner.Count -ne 1 -or
            $var.name -cnotmatch '^[A-Za-z_][A-Za-z_0-9]*$') { Unsupported }
        $init = $var.inner[0]
        if ($var.type.qualType -ceq 'int *') {
            if ($init.kind -ceq 'CXXNewExpr' -and $init.type.qualType -ceq 'int *' -and
                !$init.isArray -and !$init.isPlacement -and (Get-ChildNode $init 'IntegerLiteral')) {
                $ir.Add("alloc $($var.name)")
            } else {
                $alias = Get-LocalName $init $pointers
                if (!$alias) { Unsupported }
                $ir.Add("alias $($var.name) $alias")
            }
            $pointers[$var.id] = $var.name
        } elseif ($var.type.qualType -ceq 'int') {
            $ptr = Get-ReadPointer $init $pointers
            if (!$ptr) { Unsupported }
            $ir.Add("read $ptr")
            $values[$var.id] = $var.name
        } else { Unsupported }
    } elseif ($statement.kind -ceq 'CXXDeleteExpr') {
        $ptr = Get-FreePointer $statement $pointers
        if (!$ptr) { Unsupported }
        $ir.Add("free $ptr")
    } elseif ($Effects -and $statement.kind -ceq 'CallExpr') {
        if ($statement.inner.Count -ne 2) { Unsupported }
        $callee = $statement.inner[0]
        $ref = Get-ChildNode $callee 'DeclRefExpr'
        if ($callee.kind -cne 'ImplicitCastExpr' -or $callee.castKind -cne 'FunctionToPointerDecay' -or
            $ref.referencedDecl.kind -cne 'FunctionDecl') { Unsupported }
        $name = $callees[$ref.referencedDecl.id]
        $ptr = Get-LocalName $statement.inner[1] $pointers
        if (!$name -or !$ptr) { Unsupported }
        $ir.Add("call $name $ptr")
    } elseif ($statement.kind -ceq 'IfStmt') {
        if ($conditionalFree -ge 0 -or $statement.inner.Count -ne 2 -or
            !(Test-ArgumentCountGuard $statement.inner[0] $argCount)) { Unsupported }
        $ptr = Get-FreePointer $statement.inner[1] $pointers
        if (!$ptr) { Unsupported }
        $conditionalFree = $ir.Count
        if ($Effects) { $ir.Add("may-free $ptr") }
        else { $ir.Add("free $ptr") }
    } elseif ($statement.kind -ceq 'ReturnStmt' -and $i -eq $statements.Count - 1) {
        if ($statement.inner.Count -ne 1) { Unsupported }
        $expr = $statement.inner[0]
        $ptr = Get-ReadPointer $expr $pointers
        if ($ptr) { $ir.Add("read $ptr") }
        elseif ($expr.kind -cne 'IntegerLiteral' -and !(Get-LocalName $expr $values)) {
            Unsupported
        }
    } else { Unsupported }
}
if ($statements[-1].kind -cne 'ReturnStmt') { Unsupported }

if ($conditionalFree -ge 0 -and !$Effects) {
    for ($i = 0; $i -lt $ir.Count; $i++) {
        if ($i -ne $conditionalFree) { $ir[$i] }
    }
    '---'
}
$ir
