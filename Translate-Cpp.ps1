param(
    [Parameter(Mandatory)] [string] $Path,
    [string] $Clang = 'clang',
    [switch] $Effects,
    [string] $QtInclude,
    [switch] $SourceLocations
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

function Test-NullPointer($Node) {
    $Node.kind -ceq 'ImplicitCastExpr' -and $Node.castKind -ceq 'NullToPointer' -and
        [bool](Get-ChildNode $Node 'CXXNullPtrLiteralExpr')
}

function Format-QtLocation($Statement, [string] $Source, [string] $SourcePath) {
    $offset = $Statement.range.begin.offset
    if (!$SourceLocations -or $null -eq $offset) { return '' }
    $line = [regex]::Matches($Source.Substring(0, $offset), '\n').Count + 1
    ([string][char]9) + "# source ${SourcePath}:$line"
}

function Convert-QtMain($Main, [string] $Source, [int] $HeaderLength, [string] $SourcePath) {
    $begin = $Main.range.begin.offset
    $end = $Main.range.end
    if ($Main.kind -cne 'FunctionDecl' -or $Main.name -cne 'main' -or
        $Main.loc.file -cne '<stdin>' -or
        $null -eq $begin -or $begin -lt $HeaderLength -or $null -eq $end.offset -or
        $Source.Substring($HeaderLength, $begin - $HeaderLength).Trim() -or
        $Source.Substring($end.offset + $end.tokLen).Trim()) { Unsupported }

    $argCount = $null
    if ($Main.type.qualType -ceq 'int ()') {
        $body = Get-ChildNode $Main 'CompoundStmt'
    } elseif ($Main.type.qualType -ceq 'int (int, char **)' -and $Main.inner.Count -eq 3 -and
        $Main.inner[0].kind -ceq 'ParmVarDecl' -and $Main.inner[1].kind -ceq 'ParmVarDecl') {
        $argCount = $Main.inner[0]
        $body = $Main.inner[2]
    } else { Unsupported }
    if (!$body -or $body.inner.Count -eq 0 -or
        $body.inner[-1].kind -cne 'ReturnStmt') { Unsupported }

    $pointers = @{}
    $ir = [System.Collections.Generic.List[string]]::new()
    $branchIndex = -1
    $otherChild = ''
    for ($i = 0; $i -lt $body.inner.Count; $i++) {
        $statement = $body.inner[$i]
        if ($statement.kind -ceq 'DeclStmt') {
            $var = Get-ChildNode $statement 'VarDecl'
            if ($var.type.qualType -cne 'QObject *' -or $var.storageClass -or $var.tls -or
                $var.inner.Count -ne 1 -or $var.name -cnotmatch '^[A-Za-z_][A-Za-z_0-9]*$') {
                Unsupported
            }
            $init = $var.inner[0]
            if ($init.kind -ceq 'CXXNewExpr' -and !$init.isArray -and !$init.isPlacement -and
                $init.type.qualType -ceq 'QObject *') {
                $ctor = Get-ChildNode $init 'CXXConstructExpr'
                if ($ctor.type.qualType -cne 'QObject' -or $ctor.inner.Count -ne 1) { Unsupported }
                $arg = $ctor.inner[0]
                if ($arg.kind -ceq 'CXXDefaultArgExpr' -or (Test-NullPointer $arg)) {
                    $ir.Add("alloc $($var.name)")
                } elseif ((Get-ValueNode $arg).kind -ceq 'ConditionalOperator') {
                    $choice = Get-ValueNode $arg
                    if ($branchIndex -ge 0 -or $choice.inner.Count -ne 3 -or
                        !(Test-ArgumentCountGuard $choice.inner[0] $argCount) -or
                        $choice.inner[1].kind -cne 'DeclRefExpr' -or
                        $choice.inner[2].kind -cne 'DeclRefExpr') { Unsupported }
                    $parent = $pointers[$choice.inner[1].referencedDecl.id]
                    $otherParent = $pointers[$choice.inner[2].referencedDecl.id]
                    if (!$parent -or !$otherParent) { Unsupported }
                    $branchIndex = $ir.Count
                    $ir.Add("child $($var.name) $parent")
                    $otherChild = "child $($var.name) $otherParent"
                } else {
                    $parent = Get-LocalName $arg $pointers
                    if (!$parent) { Unsupported }
                    $ir.Add("child $($var.name) $parent")
                }
            } else {
                $alias = Get-LocalName $init $pointers
                if (!$alias) { Unsupported }
                $ir.Add("alias $($var.name) $alias")
            }
            $pointers[$var.id] = $var.name
        } elseif ($statement.kind -ceq 'CXXDeleteExpr') {
            $ptr = Get-FreePointer $statement $pointers
            if (!$ptr) { Unsupported }
            $location = Format-QtLocation $statement $Source $SourcePath
            $ir.Add("free $ptr$location")
        } elseif ($statement.kind -ceq 'CXXMemberCallExpr') {
            $member = $statement.inner[0]
            if ($member.kind -cne 'MemberExpr' -or !$member.isArrow -or
                !$member.referencedMemberDecl -or $member.inner.Count -ne 1) { Unsupported }
            $receiver = $member.inner[0]
            if ($receiver.kind -ceq 'ImplicitCastExpr' -and $receiver.castKind -ceq 'NoOp') {
                $receiver = Get-ChildNode $receiver 'ImplicitCastExpr'
            }
            $ptr = Get-LocalName $receiver $pointers
            if (!$ptr) { Unsupported }
            if ($member.name -ceq 'parent' -and $statement.inner.Count -eq 1) {
                $location = Format-QtLocation $statement $Source $SourcePath
                $ir.Add("read $ptr$location")
            } elseif ($member.name -ceq 'setParent' -and $statement.inner.Count -eq 2) {
                $arg = $statement.inner[1]
                if (Test-NullPointer $arg) {
                    $ir.Add("detach $ptr")
                } else {
                    $parent = Get-LocalName $arg $pointers
                    if (!$parent) { Unsupported }
                    $ir.Add("set-parent $ptr $parent")
                }
            } else { Unsupported }
        } elseif ($statement.kind -cne 'ReturnStmt' -or $i -ne $body.inner.Count - 1 -or
            !(Get-ChildNode $statement 'IntegerLiteral')) {
            Unsupported
        }
    }
    $ir
    if ($branchIndex -ge 0) {
        '---'
        $ir[$branchIndex] = $otherChild
        $ir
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

function Test-UniqueIntOwner($Type) {
    $name = $Type.desugaredQualType ?? $Type.qualType
    $name -cmatch '^std::unique_ptr<int(?:, std::default_delete<int>)?>$'
}

function Test-MakeUniqueInt($Node, [string] $Source) {
    if ($Node.kind -ceq 'ExprWithCleanups') {
        $Node = Get-ChildNode $Node 'CXXBindTemporaryExpr'
    }
    if ($Node.kind -ceq 'CXXBindTemporaryExpr') {
        $Node = Get-ChildNode $Node 'CallExpr'
    }
    if ($Node.kind -cne 'CallExpr' -or $Node.inner.Count -ne 2 -or
        !(Test-UniqueIntOwner $Node.type)) { return $false }
    $callee = Get-ChildNode $Node.inner[0] 'DeclRefExpr'
    $literal = Get-ChildNode $Node.inner[1] 'IntegerLiteral'
    $begin = $callee.range.begin
    $end = $callee.range.end
    if ($callee.referencedDecl.kind -cne 'FunctionDecl' -or
        $callee.referencedDecl.name -cne 'make_unique' -or
        $literal.type.qualType -cne 'int' -or $null -eq $begin.offset -or
        $null -eq $end.offset) { return $false }
    $spelling = $Source.Substring($begin.offset, $end.offset + $end.tokLen - $begin.offset)
    $spelling -cmatch '^std::make_unique\s*<\s*int\s*>$'
}

function Get-OwnerId($Member, [string] $Name, $Owners) {
    if ($Member.kind -cne 'MemberExpr' -or $Member.name -cne $Name -or
        $Member.isArrow -or $Member.inner.Count -ne 1) { return }
    $ref = $Member.inner[0]
    if ($ref.kind -ceq 'ImplicitCastExpr' -and $ref.castKind -ceq 'NoOp') {
        $ref = Get-ChildNode $ref 'DeclRefExpr'
    }
    if ($ref.kind -ceq 'DeclRefExpr' -and $ref.referencedDecl.kind -ceq 'VarDecl' -and
        $Owners.ContainsKey($ref.referencedDecl.id)) {
        $ref.referencedDecl.id
    }
}

function Get-BorrowedOwner($Node, $Owners, $EmptyOwners) {
    if ($Node.kind -cne 'CXXMemberCallExpr') { return }
    $ownerId = Get-OwnerId (Get-ChildNode $Node 'MemberExpr') 'get' $Owners
    if ($ownerId -and !$EmptyOwners.Contains($ownerId)) {
        $Owners[$ownerId]
    }
}

function Get-MovedOwnerId($Node, [string] $Source, $Owners) {
    if ($Node.kind -cne 'CXXConstructExpr' -or $Node.ctorType.qualType -cnotmatch ' &&\) noexcept$') {
        return
    }
    $call = Get-ChildNode $Node 'CallExpr'
    if ($call.inner.Count -ne 2) { return }
    $callee = Get-ChildNode $call.inner[0] 'DeclRefExpr'
    $arg = $call.inner[1]
    $begin = $callee.range.begin
    $end = $callee.range.end
    if ($callee.referencedDecl.kind -cne 'FunctionDecl' -or
        $callee.referencedDecl.name -cne 'move' -or $arg.kind -cne 'DeclRefExpr' -or
        $arg.referencedDecl.kind -cne 'VarDecl' -or $null -eq $begin.offset -or
        $null -eq $end.offset) { return }
    $name = $Source.Substring($begin.offset, $end.offset + $end.tokLen - $begin.offset)
    if ($name -ceq 'std::move' -and $Owners.ContainsKey($arg.referencedDecl.id)) {
        $arg.referencedDecl.id
    }
}

function Expand-Block($Block, [bool] $InsideLoop = $false) {
    foreach ($statement in $Block.inner) {
        if ($statement.kind -ceq 'ForStmt') {
            if ($InsideLoop -or $statement.inner.Count -ne 5 -or $statement.inner[1].kind) {
                @{ kind = 'UnsupportedBlock' }
                return
            }
            $counter = Get-ChildNode $statement.inner[0] 'VarDecl'
            $init = Get-ChildNode $counter 'IntegerLiteral'
            $test = $statement.inner[2]
            $inc = $statement.inner[3]
            $loopBody = $statement.inner[4]
            if ($counter.type.qualType -cne 'int' -or $counter.storageClass -or $init.value -cne '0' -or
                $test.kind -cne 'BinaryOperator' -or $test.opcode -cne '<' -or $test.inner.Count -ne 2 -or
                $test.inner[1].kind -cne 'IntegerLiteral' -or $test.inner[1].value -cnotmatch '^[1-4]$' -or
                $inc.kind -cne 'UnaryOperator' -or $inc.opcode -cne '++' -or
                $loopBody.kind -cne 'CompoundStmt') {
                @{ kind = 'UnsupportedBlock' }
                return
            }
            $testRef = Get-ValueNode $test.inner[0]
            $incRef = Get-ChildNode $inc 'DeclRefExpr'
            if ($testRef.kind -cne 'DeclRefExpr' -or $testRef.referencedDecl.id -cne $counter.id -or
                $incRef.referencedDecl.id -cne $counter.id) {
                @{ kind = 'UnsupportedBlock' }
                return
            }
            for ($iteration = 0; $iteration -lt [int]$test.inner[1].value; $iteration++) {
                $loopBody
                Expand-Block $loopBody $true
                @{ kind = 'ScopeExit' }
            }
        } elseif ($statement.kind -ceq 'CompoundStmt') {
            $statement
            Expand-Block $statement $InsideLoop
            @{ kind = 'ScopeExit' }
        } else {
            $statement
        }
    }
}

$source = [IO.File]::ReadAllText((Resolve-Path -LiteralPath $Path).Path)
# Allow one leading header for the selected subset.
$memoryHeader = '\A[ \t]*#[ \t]*include[ \t]+<memory>[ \t]*\r?\n(?:[ \t]*#[ \t]*include[ \t]+<utility>[ \t]*\r?\n)?'
$qtHeader = '\A[ \t]*#[ \t]*include[ \t]+<QObject>[ \t]*\r?\n'
$hasMemory = $source -cmatch $memoryHeader
$hasQt = $source -cmatch $qtHeader
$headerPattern = if ($hasQt) { $qtHeader } else { $memoryHeader }
if (($SourceLocations -and (!$hasQt -or $Path -match '[\x00-\x1f\x7f]')) -or
    (($hasMemory -or $hasQt) -and $Effects) -or
    ($source -creplace $headerPattern, '') -cmatch '[^\x09\x0a\x0d\x20-\x7e]|[#\\]|%:|\?\?') {
    Unsupported
}

$compiler = (Get-Command $Clang -CommandType Application -TotalCount 1).Source
if ($hasQt) {
    if (!$QtInclude) { Unsupported }
    $headerLength = [regex]::Match($source, $qtHeader).Length
    $compilerArgs = @(
        '--driver-mode=g++', '-std=c++17', '-I', $QtInclude, '-I', (Join-Path $QtInclude 'QtCore'),
        '-fsyntax-only', '-Xclang', '-ast-dump=json', '-Xclang', '-ast-dump-filter=main', '-x', 'c++', '-'
    )
    $json = $source | & $compiler @compilerArgs
    if ($LASTEXITCODE -ne 0 -or !$json) { Unsupported }
    # The filtered dump emits one unindented JSON object per matching declaration.
    # Only accept a primary-source main spanning the input after the include.
    $declarations = ($json -join [char]10) -csplit '(?m)(?=^\{)'
    $main = $declarations[-1] | ConvertFrom-Json
    Convert-QtMain $main $source $headerLength $Path
    return
}
$json = $source | & $compiler --driver-mode=g++ -std=c++17 -fsyntax-only -Xclang -ast-dump=json -x c++ -
if ($LASTEXITCODE -ne 0) { Unsupported }
$ast = ($json -join "`n") | ConvertFrom-Json
$decls = @($ast.inner | Where-Object {
    $location = $_.loc.expansionLoc ?? $_.loc
    !$_.isImplicit -and !$location.includedFrom
})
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
$pointerNames = @{}
$owners = @{}
$emptyOwners = [System.Collections.Generic.HashSet[string]]::new()
$usedNames = [System.Collections.Generic.HashSet[string]]::new([StringComparer]::Ordinal)
$scopes = [System.Collections.Generic.Stack[System.Collections.Generic.List[string]]]::new()
$scopes.Push([System.Collections.Generic.List[string]]::new())
$values = @{}
$ir = [System.Collections.Generic.List[string]]::new()
$conditionalFree = -1
$statements = if ($hasMemory) { @(Expand-Block $body) } else { @($body.inner) }
$statements = @($statements)
for ($i = 0; $i -lt $statements.Count; $i++) {
    $statement = $statements[$i]
    if ($hasMemory -and $statement.kind -ceq 'CompoundStmt') {
        $scopes.Push([System.Collections.Generic.List[string]]::new())
    } elseif ($hasMemory -and $statement.kind -ceq 'ScopeExit') {
        $localOwners = $scopes.Pop()
        for ($j = $localOwners.Count - 1; $j -ge 0; $j--) {
            $ownerId = $localOwners[$j]
            if (!$emptyOwners.Remove($ownerId)) { $ir.Add("free $($owners[$ownerId])") }
            $owners.Remove($ownerId)
        }
    } elseif ($statement.kind -ceq 'DeclStmt') {
        $var = Get-ChildNode $statement 'VarDecl'
        if (!$var -or $var.storageClass -or $var.tls -or $var.inner.Count -ne 1 -or
            $var.name -cnotmatch '^[A-Za-z_][A-Za-z_0-9]*$') { Unsupported }
        $init = $var.inner[0]
        $name = $var.name
        $pointers.Remove($var.id)
        if ($hasMemory -and !$usedNames.Add($name)) {
            # Use a name that cannot collide with a C++ identifier.
            $name = "0_$i"
        }
        if ($hasMemory -and (Test-UniqueIntOwner $var.type)) {
            if (Test-MakeUniqueInt $init $source) {
                $ir.Add("alloc $name")
            } else {
                $moved = Get-MovedOwnerId $init $source $owners
                if (!$moved) { Unsupported }
                if ($emptyOwners.Add($moved)) {
                    $ir.Add("alias $name $($owners[$moved])")
                } else {
                    [void] $emptyOwners.Add($var.id)
                }
            }
            $owners[$var.id] = $name
            $scopes.Peek().Add($var.id)
        } elseif ($var.type.qualType -ceq 'int *') {
            $pointerNames[$var.id] = $name
            if ($hasMemory -and $init.kind -ceq 'ImplicitCastExpr' -and
                $init.castKind -ceq 'NullToPointer' -and
                (Get-ChildNode $init 'CXXNullPtrLiteralExpr')) {
                continue
            }
            if ($init.kind -ceq 'CXXNewExpr' -and $init.type.qualType -ceq 'int *' -and
                !$init.isArray -and !$init.isPlacement -and (Get-ChildNode $init 'IntegerLiteral')) {
                $ir.Add("alloc $name")
            } else {
                $alias = Get-LocalName $init $pointers
                if (!$alias -and $hasMemory) {
                    $alias = Get-BorrowedOwner $init $owners $emptyOwners
                }
                if (!$alias) { Unsupported }
                $ir.Add("alias $name $alias")
            }
            $pointers[$var.id] = $name
        } elseif ($var.type.qualType -ceq 'int') {
            $ptr = Get-ReadPointer $init $pointers
            if (!$ptr) { Unsupported }
            $ir.Add("read $ptr")
            $values[$var.id] = $var.name
        } else { Unsupported }
    } elseif ($hasMemory -and $statement.kind -ceq 'BinaryOperator' -and
        $statement.opcode -ceq '=' -and $statement.inner.Count -eq 2) {
        $target = $statement.inner[0]
        if ($target.kind -cne 'DeclRefExpr' -or $target.referencedDecl.kind -cne 'VarDecl') {
            Unsupported
        }
        $targetId = $target.referencedDecl.id
        $name = $pointerNames[$targetId]
        $alias = Get-BorrowedOwner $statement.inner[1] $owners $emptyOwners
        if (!$name -or !$alias) { Unsupported }
        $pointers[$targetId] = $name
        $ir.Add("alias $name $alias")
    } elseif ($hasMemory -and $statement.kind -ceq 'CXXMemberCallExpr') {
        if ($statement.inner.Count -ne 2 -or
            $statement.inner[1].kind -cne 'CXXDefaultArgExpr') { Unsupported }
        $ownerId = Get-OwnerId $statement.inner[0] 'reset' $owners
        if (!$ownerId) { Unsupported }
        if ($emptyOwners.Add($ownerId)) { $ir.Add("free $($owners[$ownerId])") }
    } elseif ($statement.kind -ceq 'CXXDeleteExpr') {
        if ($hasMemory) { Unsupported }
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
        if ($hasMemory) { Unsupported }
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
