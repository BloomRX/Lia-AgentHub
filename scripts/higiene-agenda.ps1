<#
.SYNOPSIS
Planeja a agenda de higiene do Lia Agent Hub no Windows.
.DESCRIPTION
Instala por padrao em modo simulado. Para registrar a tarefa, use -Aplicar
somente apos confirmacao direta do Lucas. Requer python.exe 3.11 ou posterior no PATH.
.EXAMPLE
.\scripts\higiene-agenda.ps1 -DirHigiene 'C:\Lia\higiene' -Json
.EXAMPLE
.\scripts\higiene-agenda.ps1 -Operacao Estado -Json
.EXAMPLE
.\scripts\higiene-agenda.ps1 -Operacao Remover
#>
[CmdletBinding()]
param(
    [ValidateSet('Instalar', 'Remover', 'Estado')]
    [string]$Operacao = 'Instalar',
    [string]$IntervaloMin,
    [string]$Pythonw,
    [string]$Script,
    [string]$DirHigiene,
    [string]$Nome,
    [switch]$Aplicar,
    [switch]$Json
)

$argumentos = @(
    '-X', 'utf8', (Join-Path $PSScriptRoot 'higiene_run.pyw'),
    "--$($Operacao.ToLowerInvariant())-agenda"
)
foreach ($opcao in @{
    IntervaloMin = '--intervalo-min'
    Pythonw = '--pythonw'
    Script = '--script'
    DirHigiene = '--dir-higiene'
    Nome = '--nome'
}.GetEnumerator()) {
    if ($PSBoundParameters.ContainsKey($opcao.Key)) {
        $argumentos += @($opcao.Value, $PSBoundParameters[$opcao.Key])
    }
}
if ($Aplicar) { $argumentos += '--aplicar' }
if ($Json) { $argumentos += '--json' }

& python.exe @argumentos
exit $LASTEXITCODE
