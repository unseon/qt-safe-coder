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

function Unwrap-Ast($Node, [string[]] $Kinds) {
    while ($Node.kind -cin $Kinds -and $Node.inner.Count -eq 1) {
        $Node = $Node.inner[0]
    }
    $Node
}

function Get-AstType($Node) {
    $Node.type.desugaredQualType ?? $Node.type.qualType
}

function Get-DeclId($Node) {
    if ($Node.kind -ceq 'DeclRefExpr' -and $Node.referencedDecl.kind -ceq 'VarDecl') {
        $Node.referencedDecl.id
    }
}

function Get-MemberReceiver($Node, [string] $Name, [int] $Arguments) {
    if ($Node.kind -cne 'CXXMemberCallExpr' -or $Node.inner.Count -ne ($Arguments + 1)) { return }
    $member = $Node.inner[0]
    if ($member.kind -ceq 'MemberExpr' -and !$member.isArrow -and
        $member.name -ceq $Name -and $member.referencedMemberDecl -and $member.inner.Count -eq 1) {
        Unwrap-Ast $member.inner[0] @('ImplicitCastExpr')
    }
}

function Test-EraseBegin($Call, [string] $VectorId) {
    $receiver = Get-DeclId (Get-MemberReceiver $Call 'erase' 1)
    if (!$receiver -or $receiver -cne $VectorId) { return $false }
    $iterator = Unwrap-Ast $Call.inner[1] @('ImplicitCastExpr', 'CXXConstructExpr', 'MaterializeTemporaryExpr')
    (Get-DeclId (Get-MemberReceiver $iterator 'begin' 0)) -ceq $VectorId
}

function Get-VectorInitializer($Node) {
    $ctor = Unwrap-Ast $Node @('ExprWithCleanups')
    if ($ctor.kind -cne 'CXXConstructExpr' -or $ctor.inner.Count -ne 2 -or
        $ctor.inner[1].kind -cne 'CXXDefaultArgExpr') { return }
    $list = Unwrap-Ast $ctor.inner[0] @('CXXStdInitializerListExpr', 'MaterializeTemporaryExpr')
    if ($list.kind -ceq 'InitListExpr' -and $list.inner.Count -eq 1) { $list.inner[0] }
}

function Convert-IntVectorMain($Body, [string] $Source) {
    $vectorId = $null
    $vectorType = $null
    $elements = [System.Collections.Generic.List[string]]::new()
    $pointers = @{}
    $ir = [System.Collections.Generic.List[string]]::new()
    $next = 0
    $statements = @($Body.inner)
    if (!$statements.Count -or $statements[-1].kind -cne 'ReturnStmt') { Unsupported }

    for ($i = 0; $i -lt $statements.Count; $i++) {
        $statement = Unwrap-Ast $statements[$i] @('ExprWithCleanups')
        if ($statement.kind -ceq 'DeclStmt') {
            $var = Get-ChildNode $statement 'VarDecl'
            if (!$var -or $var.storageClass -or $var.tls -or $var.inner.Count -ne 1 -or
                $var.name -cnotmatch '^[A-Za-z_][A-Za-z_0-9]*$') { Unsupported }
            $init = $var.inner[0]
            $type = Get-AstType $var
            if (!$vectorId -and $type -cin @('std::vector<int>', 'std::vector<std::unique_ptr<int>>')) {
                $vectorId = $var.id
                $vectorType = $type
                if ($type -ceq 'std::vector<int>') {
                    if ((Get-VectorInitializer $init).kind -cne 'IntegerLiteral') { Unsupported }
                    $ir.Add('alloc 0_buffer')
                    $ir.Add('child 0_element 0_buffer')
                } elseif ($init.kind -cne 'CXXConstructExpr' -or $init.inner.Count -ne 0) {
                    Unsupported
                }
            } elseif ($type -ceq 'int *' -and $vectorId) {
                if ($vectorType -ceq 'std::vector<int>') {
                    if ($init.kind -cne 'UnaryOperator' -or $init.opcode -cne '&' -or
                        $init.inner.Count -ne 1 -or
                        (Get-DeclId (Get-MemberReceiver $init.inner[0] 'front' 0)) -cne $vectorId) {
                        Unsupported
                    }
                    $target = '0_element'
                } else {
                    $access = Get-MemberReceiver $init 'get' 0
                    if ($access.kind -cne 'CXXOperatorCallExpr' -or $access.inner.Count -ne 3 -or
                        (Get-ChildNode $access.inner[0] 'DeclRefExpr').referencedDecl.name -cne 'operator[]' -or
                        (Get-DeclId $access.inner[1]) -cne $vectorId) { Unsupported }
                    $index = Unwrap-Ast $access.inner[2] @('ImplicitCastExpr')
                    if ($index.kind -cne 'IntegerLiteral' -or $index.value -cnotmatch '^\d{1,8}$' -or
                        [int]$index.value -ge $elements.Count) { Unsupported }
                    $target = $elements[[int]$index.value]
                }
                $pointers[$var.id] = $var.name
                $ir.Add("alias $($var.name) $target")
            } else { Unsupported }
        } elseif ($statement.kind -ceq 'CXXMemberCallExpr' -and $vectorId) {
            $method = $statement.inner[0].name
            if ($vectorType -ceq 'std::vector<std::unique_ptr<int>>') {
                if ($method -ceq 'push_back' -and
                    (Get-DeclId (Get-MemberReceiver $statement 'push_back' 1)) -ceq $vectorId) {
                    $item = Get-ChildNode $statement.inner[1] 'CXXBindTemporaryExpr'
                    if ($statement.inner[1].kind -cne 'MaterializeTemporaryExpr' -or
                        !(Test-MakeUniqueInt $item $Source)) { Unsupported }
                    $target = "0_pointee_$next"
                    $next++
                    $elements.Add($target)
                    $ir.Add("alloc $target")
                } elseif ($elements.Count -gt 0 -and (Test-EraseBegin $statement $vectorId)) {
                    $ir.Add("free $($elements[0])")
                    $elements.RemoveAt(0)
                } else { Unsupported }
            } else {
                if ((Get-DeclId (Get-MemberReceiver $statement 'reserve' 1)) -cne $vectorId) {
                    Unsupported
                }
                $arg = $statement.inner[1]
                $grows = $arg.kind -ceq 'BinaryOperator' -and $arg.opcode -ceq '+' -and
                    $arg.inner.Count -eq 2
                if ($grows) {
                    $one = Unwrap-Ast $arg.inner[1] @('ImplicitCastExpr')
                    if ($one.kind -cne 'IntegerLiteral' -or $one.value -cne '1') { Unsupported }
                    $arg = $arg.inner[0]
                }
                if ((Get-DeclId (Get-MemberReceiver $arg 'capacity' 0)) -cne $vectorId) { Unsupported }
                if ($grows) {
                    $ir.Add('free 0_buffer')
                    $ir.Add('alloc 0_buffer')
                    $ir.Add('child 0_element 0_buffer')
                }
            }
        } elseif ($statement.kind -ceq 'ReturnStmt' -and $i -eq $statements.Count - 1) {
            if ($statement.inner.Count -ne 1) { Unsupported }
            $read = Get-ReadPointer $statement.inner[0] $pointers
            if ($read) { $ir.Add("read $read") }
            elseif ($statement.inner[0].kind -cne 'IntegerLiteral') { Unsupported }
        } else { Unsupported }
    }
    $ir
}

function Test-StaticCall($Call, [string] $Function, [int] $Arguments, [string] $Source) {
    if ($Call.kind -cne 'CallExpr' -or $Call.inner.Count -ne ($Arguments + 1)) { return $false }
    $callee = Get-ChildNode $Call.inner[0] 'DeclRefExpr'
    $begin = $callee.range.begin
    $end = $callee.range.end
    if ($callee.referencedDecl.kind -cne 'CXXMethodDecl' -or $null -eq $begin.offset -or
        $null -eq $end.offset) { return $false }
    $spelling = $Source.Substring($begin.offset, $end.offset + $end.tokLen - $begin.offset)
    $spelling -ceq $Function
}

function Test-EnumValue($Node, [string] $Type, [string] $Value) {
    $enum = Unwrap-Ast $Node @('ImplicitCastExpr')
    $enum.kind -ceq 'DeclRefExpr' -and $enum.referencedDecl.kind -ceq 'EnumConstantDecl' -and
        $enum.referencedDecl.name -ceq $Value -and (Get-AstType $enum) -ceq $Type
}

function Get-AddressedLocal($Node) {
    if ($Node.kind -ceq 'UnaryOperator' -and $Node.opcode -ceq '&') {
        Get-DeclId (Get-ChildNode $Node 'DeclRefExpr')
    }
}

function Get-GuardedCapture($Guard) {
    if ($Guard.kind -cne 'ImplicitCastExpr' -or $Guard.castKind -cne 'PointerToBoolean') { return }
    $conversion = Get-ChildNode $Guard 'ImplicitCastExpr'
    if ($conversion.castKind -cne 'UserDefinedConversion') { return }
    $call = Get-ChildNode $conversion 'CXXMemberCallExpr'
    Get-DeclId (Get-MemberReceiver $call 'operator QObject *' 0)
}

function Get-CallbackAccess($Call, [bool] $Guarded) {
    if ($Call.kind -cne 'CXXMemberCallExpr' -or $Call.inner.Count -ne 1) { return }
    $member = $Call.inner[0]
    if ($member.kind -cne 'MemberExpr' -or $member.name -cne 'parent' -or !$member.isArrow -or
        !$member.referencedMemberDecl -or $member.inner.Count -ne 1) { return }
    $receiver = Unwrap-Ast $member.inner[0] @('ImplicitCastExpr')
    if (!$Guarded) {
        Get-DeclId $receiver
    } elseif ($receiver.kind -ceq 'CXXOperatorCallExpr' -and $receiver.inner.Count -eq 2 -and
        (Get-ChildNode $receiver.inner[0] 'DeclRefExpr').referencedDecl.name -ceq 'operator->') {
        Get-DeclId $receiver.inner[1]
    }
}

function Convert-QueuedCapture($Argument, $Pointers, $Guards) {
    $lambda = Unwrap-Ast $Argument @('MaterializeTemporaryExpr', 'CXXBindTemporaryExpr')
    if ($lambda.kind -cne 'LambdaExpr' -or $lambda.inner.Count -ne 3 -or
        $lambda.inner[0].kind -cne 'CXXRecordDecl') { return }
    $capture = $lambda.inner[1]
    $body = $lambda.inner[2]
    if ($body.kind -cne 'CompoundStmt' -or $body.inner.Count -ne 1) { return }
    $call = $body.inner[0]
    if ($capture.kind -ceq 'ImplicitCastExpr' -and $capture.castKind -ceq 'LValueToRValue') {
        $id = Get-DeclId (Get-ChildNode $capture 'DeclRefExpr')
        if ($id -and $Pointers[$id] -and (Get-CallbackAccess $call $false) -ceq $id) {
            @{ mode = 'queue'; ptr = $Pointers[$id] }
        }
    } elseif ($capture.kind -ceq 'CXXConstructExpr' -and (Get-AstType $capture) -ceq 'QPointer<QObject>') {
        $id = Get-DeclId (Unwrap-Ast $capture @('CXXConstructExpr', 'ImplicitCastExpr'))
        if ($id -and $Guards[$id] -and $call.kind -ceq 'IfStmt' -and $call.inner.Count -eq 2 -and
            (Get-GuardedCapture $call.inner[0]) -ceq $id -and
            (Get-CallbackAccess $call.inner[1] $true) -ceq $id) {
            @{ mode = 'queue-guarded'; ptr = $Guards[$id] }
        }
    }
}

function Convert-QtMain($Main, [string] $Source, [int] $HeaderLength, [string] $SourcePath,
    [bool] $QtMode = $true, [bool] $EventMode = $false) {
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
    if (!$QtMode) {
        Convert-IntVectorMain $body $Source
        return
    }

    $pointers = @{}
    $stackObjects = @{}
    $guards = @{}
    $rawVector = $null
    $rawVectorCount = 0
    $application = $false
    $pendingDelete = $null
    $callbackContext = $null
    $nextCallback = 0
    $ir = [System.Collections.Generic.List[string]]::new()
    $branchIndex = -1
    $otherChild = ''
    for ($i = 0; $i -lt $body.inner.Count; $i++) {
        $statement = Unwrap-Ast $body.inner[$i] @('ExprWithCleanups')
        if ($statement.kind -ceq 'DeclStmt') {
            $var = Get-ChildNode $statement 'VarDecl'
            if (!$var -or $var.storageClass -or $var.tls -or
                $var.inner.Count -ne 1 -or $var.name -cnotmatch '^[A-Za-z_][A-Za-z_0-9]*$') {
                Unsupported
            }
            $init = $var.inner[0]
            $type = Get-AstType $var
            if ($type -ceq 'std::vector<QObject *>') {
                $entry = Get-LocalName (Get-VectorInitializer $init) $pointers
                if (!$entry -or $rawVector) { Unsupported }
                $rawVector = $var.id
                $rawVectorCount = 1
                continue
            }
            if ($EventMode -and $type -ceq 'QCoreApplication') {
                $argv = Get-ValueNode $init.inner[1]
                if ($application -or $i -ne 0 -or !$argCount -or
                    $init.kind -cne 'CXXConstructExpr' -or $init.inner.Count -ne 3 -or
                    $init.inner[0].kind -cne 'DeclRefExpr' -or
                    $init.inner[0].referencedDecl.id -cne $argCount.id -or
                    $argv.kind -cne 'DeclRefExpr' -or
                    $argv.referencedDecl.id -cne $Main.inner[1].id -or
                    $init.inner[2].kind -cne 'CXXDefaultArgExpr') { Unsupported }
                $application = $true
                continue
            }
            if ($EventMode -and $type -ceq 'QObject') {
                if (!$application -or $init.kind -cne 'CXXConstructExpr' -or
                    !(Get-ChildNode $init 'CXXDefaultArgExpr')) { Unsupported }
                $stackObjects[$var.id] = $var.name
                $ir.Add("alloc $($var.name)")
                continue
            }
            if ($EventMode -and $type -ceq 'QPointer<QObject>') {
                $ctor = Unwrap-Ast $init @('ImplicitCastExpr', 'ExprWithCleanups')
                if ($ctor.kind -cne 'CXXConstructExpr' -or $ctor.inner.Count -ne 1) { Unsupported }
                $target = Get-LocalName $ctor.inner[0] $pointers
                if (!$target) { Unsupported }
                $guards[$var.id] = $target
                continue
            }
            if ($type -cne 'QObject *') { Unsupported }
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
            if ($pendingDelete) { Unsupported }
            $ptr = Get-FreePointer $statement $pointers
            if (!$ptr) { Unsupported }
            $location = Format-QtLocation $statement $Source $SourcePath
            $ir.Add("free $ptr$location")
        } elseif ($statement.kind -ceq 'CXXMemberCallExpr') {
            if ($rawVector -and (Test-EraseBegin $statement $rawVector)) {
                if (!$rawVectorCount) { Unsupported }
                $rawVectorCount--
                continue
            }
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
            } elseif ($member.name -ceq 'deleteLater' -and $statement.inner.Count -eq 1 -and $application) {
                if ($pendingDelete) { Unsupported }
                $pendingDelete = $ptr
                $ir.Add("schedule-delete $ptr")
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
        } elseif ($application -and
            (Test-StaticCall $statement 'QMetaObject::invokeMethod' 3 $Source)) {
            $context = Get-AddressedLocal $statement.inner[1]
            $capture = Convert-QueuedCapture $statement.inner[2] $pointers $guards
            if (!$context -or !$stackObjects[$context] -or $callbackContext -or $pendingDelete -or
                !$capture -or !(Test-EnumValue $statement.inner[3] 'Qt::ConnectionType' 'QueuedConnection')) {
                Unsupported
            }
            $callbackContext = $context
            $ir.Add("$($capture.mode) 0_callback_$nextCallback $($stackObjects[$context]) $($capture.ptr)")
        } elseif ($application -and
            (Test-StaticCall $statement 'QCoreApplication::sendPostedEvents' 2 $Source)) {
            if ((Test-NullPointer $statement.inner[1]) -and
                (Test-EnumValue $statement.inner[2] 'QEvent::Type' 'DeferredDelete') -and $pendingDelete) {
                $location = Format-QtLocation $statement $Source $SourcePath
                $ir.Add("deliver-delete $pendingDelete$location")
                $pendingDelete = $null
            } elseif ($callbackContext -and (Get-AddressedLocal $statement.inner[1]) -ceq $callbackContext -and
                (Test-EnumValue $statement.inner[2] 'QEvent::Type' 'MetaCall')) {
                $ir.Add("invoke 0_callback_$nextCallback")
                $nextCallback++
                $callbackContext = $null
            } else { Unsupported }
        } elseif ($statement.kind -cne 'ReturnStmt' -or $i -ne $body.inner.Count - 1 -or
            !(Get-ChildNode $statement 'IntegerLiteral')) {
            Unsupported
        }
    }
    if ($callbackContext -or $pendingDelete) { Unsupported }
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
$qtHeader = '\A[ \t]*#[ \t]*include[ \t]+<QObject>[ \t]*\r?\n(?:[ \t]*#[ \t]*include[ \t]+<vector>[ \t]*\r?\n)?'
$eventHeader = '\A#include <QCoreApplication>\r?\n#include <QEvent>\r?\n(?:#include <QMetaObject>\r?\n)?#include <QObject>\r?\n(?:#include <QPointer>\r?\n)?'
$vectorHeader = '\A(?:#include <memory>\r?\n)?#include <vector>\r?\n'
$hasEvent = $source -cmatch $eventHeader
$hasVector = $source -cmatch $vectorHeader
$hasMemory = !$hasVector -and $source -cmatch $memoryHeader
$hasQt = $hasEvent -or $source -cmatch $qtHeader
$headerPattern = if ($hasEvent) { $eventHeader } elseif ($hasQt) { $qtHeader }
    elseif ($hasVector) { $vectorHeader } else { $memoryHeader }
if (($SourceLocations -and (!$hasQt -or $Path -match '[\x00-\x1f\x7f]')) -or
    (($hasMemory -or $hasQt -or $hasVector) -and $Effects) -or
    ($source -creplace $headerPattern, '') -cmatch '[^\x09\x0a\x0d\x20-\x7e]|[#\\]|%:|\?\?') {
    Unsupported
}

$compiler = (Get-Command $Clang -CommandType Application -TotalCount 1).Source
if ($hasQt -or $hasVector) {
    $headerLength = [regex]::Match($source, $headerPattern).Length
    $compilerArgs = @('--driver-mode=g++', '-std=c++17')
    if ($hasQt) {
        if (!$QtInclude) { Unsupported }
        $compilerArgs += @('-I', $QtInclude, '-I', (Join-Path $QtInclude 'QtCore'))
    }
    $compilerArgs += @('-fsyntax-only', '-Xclang', '-ast-dump=json',
        '-Xclang', '-ast-dump-filter=main', '-x', 'c++', '-')
    $json = $source | & $compiler @compilerArgs
    if ($LASTEXITCODE -ne 0 -or !$json) { Unsupported }
    # The filtered dump emits one unindented JSON object per matching declaration.
    # Only accept a primary-source main spanning the input after the include.
    $declarations = ($json -join [char]10) -csplit '(?m)(?=^\{)'
    $main = $declarations[-1] | ConvertFrom-Json
    Convert-QtMain $main $source $headerLength $Path $hasQt $hasEvent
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
