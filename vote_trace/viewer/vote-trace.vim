" A vote trace (python -m vote_trace.viewer.text) as a tree to walk in vim, the way netrw walks a directory: a row is a
" call, and a row marked ▸ has rows under it that <CR> shows. `vote-trace --vim vote.json` opens it; by hand:
"
"     vim -S vote_trace/viewer/vote-trace.vim vote.txt
"
" The buffer is drawn from the text and is not the file: nothing is written back. It uses no folds.
" A vote the list shows as `not traced` is traced when it is opened: `g:vote_trace_command` (a list, set by
" `vote-trace --vim`) is run with the vote added, in the background where vim has jobs, and its text takes
" the place of the row.
scriptencoding utf-8

let s:help = [
      \ '" ' . repeat('=', 96),
      \ '" Votes as call traces: a row is a call, (who => whom).function(arguments); ▸ has rows under it',
      \ '"   <CR>:open/close one level  s:open what the script tells  O:open all under it  -:to the row above',
      \ '"   E:open everything  C:close everything  i:hide/show the lines about a vote  q:quit   to search every call: E, then /',
      \ '"   a vote that is not traced is traced when opened (takes a while, kept afterwards)   R:trace the vote again',
      \ '" ' . repeat('=', 96)]
" A row the script of the vote itself tells of starts with its chain: `3 ETHEREUM  (...)`, `ARBITRUM  (...)`.
" A line about a vote starts with what it tells; one that goes on from the line before, with that much room.
let s:about = '^\%(\%(description\|votes\|created\|executed\|check\|script\|simulated\|chains\|to create\|to execute\) \{2,}\| \{13}\)'
let s:stub = '^\%(ownership\|parameter\) \d\+ .\{-}· not traced'
let s:chain = '^\%(\d\+ \)\?\u[A-Z0-9]*\%( [A-Z0-9]\+\)\{-}  '

function! s:Parse(lines) abort
  let l:rows = []
  for l:line in a:lines
    if l:line ==# '' || l:line =~# '^# vim:' || l:line =~# '^"'
      continue
    endif
    let l:indent = strlen(matchstr(l:line, '^ *'))
    let l:depth = l:indent / 2
    if !empty(l:rows) && l:depth > l:rows[-1].depth + 1  " no row stands two levels under another: the line goes on
      let l:depth = l:rows[-1].depth
    endif
    let l:text = strpart(l:line, l:depth * 2)
    " `about`: a line about the vote, shown when asked for (i). One that tells of a failed check is always shown.
    let l:about = l:depth == 1 && l:text =~# s:about
    let l:alarm = l:about && (l:text =~# '✗' || (l:text =~# '^ ' && !empty(l:rows) && l:rows[-1].alarm))
    call add(l:rows, {'depth': l:depth, 'text': l:text, 'open': 0, 'kids': 0, 'about': l:about && !l:alarm, 'alarm': l:alarm,
          \ 'stub': l:depth == 0 && l:text =~# s:stub, 'busy': 0})
  endfor
  for l:i in range(len(l:rows) - 1)
    let l:rows[l:i].kids = l:rows[l:i + 1].depth > l:rows[l:i].depth
  endfor
  return l:rows
endfunction

" Draw the rows whose every row above is open, and keep the cursor on the row it was on.
function! s:Render(...) abort
  let l:keep = a:0 ? a:1 : get(b:vt_shown, line('.') - 1, -1)
  let l:lines = copy(s:help)
  let l:shown = repeat([-1], len(s:help))
  let l:under = -1
  let l:i = -1
  for l:row in b:vt_rows
    let l:i += 1
    if (l:under >= 0 && l:row.depth > l:under) || (l:row.about && !b:vt_about)
      continue
    endif
    let l:under = l:row.kids && !l:row.open ? l:row.depth : -1
    let l:text = l:row.busy ? substitute(substitute(l:row.text, ' · not traced', '', ''), '^\S\+ \d\+', '& · tracing…', '') : l:row.text
    call add(l:lines, repeat('  ', l:row.depth) . (l:row.kids ? (l:row.open ? '▾ ' : '▸ ') : l:row.stub ? '▸ ' : '  ') . l:text)
    call add(l:shown, l:i)
  endfor
  let l:old = empty(b:vt_shown) ? [] : getline(1, '$')
  let b:vt_shown = l:shown
  setlocal modifiable noreadonly
  if empty(l:old)  " the first time: the text of the file gives way to the tree
    silent %delete _
    call setline(1, l:lines)
  else  " afterwards only the rows that appear or go are touched, so the screen is not drawn again as a whole
    let l:head = 0
    while l:head < len(l:old) && l:head < len(l:lines) && l:old[l:head] ==# l:lines[l:head]
      let l:head += 1
    endwhile
    let l:tail = 0
    while l:tail < len(l:old) - l:head && l:tail < len(l:lines) - l:head && l:old[-1 - l:tail] ==# l:lines[-1 - l:tail]
      let l:tail += 1
    endwhile
    if len(l:old) - l:tail > l:head
      silent execute (l:head + 1) . ',' . (len(l:old) - l:tail) . 'delete _'
    endif
    if len(l:lines) - l:tail > l:head
      call append(l:head, l:lines[l:head : len(l:lines) - l:tail - 1])
    endif
  endif
  setlocal nomodifiable nomodified
  let l:at = index(l:shown, l:keep)
  while l:at < 0 && l:keep > 0  " the row of the cursor is gone: the nearest row above it
    let l:keep -= 1
    let l:at = index(l:shown, l:keep)
  endwhile
  call cursor(l:at >= 0 ? l:at + 1 : len(s:help) + 1, 1)
  call search('\S', 'c', line('.'))
endfunction

function! s:Here() abort
  return get(b:vt_shown, line('.') - 1, -1)
endfunction

" Open a row: `how` is 0 for the rows right under it, 1 for what the script itself tells under it as well (the
" calls of a broadcast, the call that an `execute` hands on, but not what the simulation adds), 2 for everything.
function! s:Open(i, how) abort
  let l:rows = b:vt_rows
  let l:rows[a:i].open = 1
  let l:j = a:i + 1
  while a:how && l:j < len(l:rows) && l:rows[l:j].depth > l:rows[a:i].depth
    if l:rows[l:j].kids && (a:how == 2 || (l:rows[l:j].text =~# s:chain && l:rows[l:j + 1].text =~# s:chain))
      let l:rows[l:j].open = 1
    endif
    let l:j += 1
  endwhile
endfunction

" The row of the vote that a row belongs to.
function! s:Vote(i) abort
  let l:i = a:i
  while l:i > 0 && b:vt_rows[l:i].depth > 0
    let l:i -= 1
  endwhile
  return l:i
endfunction

" Trace the vote of a row and put its text in the place of what is shown of it now.
function! s:Fetch(i, fresh) abort
  let l:row = b:vt_rows[a:i]
  let l:vote = matchlist(l:row.text, '^\(ownership\|parameter\) \(\d\+\)')
  if empty(l:vote)
    echo 'a draft is not traced from the chain'
    return
  elseif !exists('g:vote_trace_command')
    echo 'opened without the tool: `vote-trace --vim` traces a vote when it is opened'
    return
  elseif l:row.busy
    echo l:vote[1] . ' ' . l:vote[2] . ' is being traced'
    return
  endif
  let s:fetches = get(s:, 'fetches', 0) + 1
  let l:row.busy = s:fetches
  let l:out = tempname()
  let l:command = g:vote_trace_command + (a:fresh ? ['--fresh'] : []) + [l:vote[1] . ':' . l:vote[2]]
  call s:Render()
  if exists('*job_start')
    let l:row.job = job_start(l:command, {'out_io': 'file', 'out_name': l:out, 'err_io': 'file', 'err_name': l:out . '.err',
          \ 'exit_cb': function('s:Fetched', [bufnr('%'), l:row.busy, l:out])})
  else  " no jobs in this editor: it waits
    redraw
    echo 'tracing ' . l:vote[1] . ' ' . l:vote[2] . '…'
    call writefile(systemlist(l:command), l:out)
    call writefile([], l:out . '.err')
    call s:Fetched(bufnr('%'), l:row.busy, l:out, 0, v:shell_error)
  endif
endfunction

function! s:Fetched(buffer, fetch, out, job, status) abort
  let l:rows = getbufvar(a:buffer, 'vt_rows', [])
  let l:i = index(map(copy(l:rows), 'v:val.busy'), a:fetch)
  let l:text = filereadable(a:out) ? readfile(a:out) : []
  let l:said = filter(filereadable(a:out . '.err') ? readfile(a:out . '.err') : [], 'v:val !~# "^vote-trace: tracing"')
  call delete(a:out)
  call delete(a:out . '.err')
  if l:i < 0 || bufnr('%') != a:buffer
    return
  endif
  let l:here = s:Here()
  let l:rows[l:i].busy = 0
  if a:status || empty(l:text)
    echohl ErrorMsg
    echomsg 'not traced: ' . get(l:said, -1, 'the tool gave nothing')
    echohl None
    call s:Render()
    return
  endif
  let l:end = l:i + 1
  while l:end < len(l:rows) && l:rows[l:end].depth > 0
    let l:end += 1
  endwhile
  let l:new = s:Parse(l:text)
  let l:new[0].open = 1
  let b:vt_rows = (l:i ? l:rows[: l:i - 1] : []) + l:new + l:rows[l:end :]
  call s:Render(l:here < l:i ? l:here : l:here < l:end ? l:i : l:here + len(l:new) - (l:end - l:i))
endfunction

function! s:Again() abort
  if s:Here() >= 0
    call s:Fetch(s:Vote(s:Here()), 1)
  endif
endfunction

function! s:Toggle(how) abort
  let l:i = s:Here()
  if l:i >= 0 && b:vt_rows[l:i].stub
    call s:Fetch(l:i, 0)
    return
  endif
  if l:i < 0 || !b:vt_rows[l:i].kids
    return
  endif
  if b:vt_rows[l:i].open && !a:how
    let b:vt_rows[l:i].open = 0
  else
    call s:Open(l:i, a:how)
  endif
  call s:Render(l:i)
endfunction

function! s:Parent() abort
  let l:i = s:Here()
  if l:i < 0
    return
  endif
  let l:j = l:i - 1
  while l:j >= 0 && b:vt_rows[l:j].depth >= b:vt_rows[l:i].depth
    let l:j -= 1
  endwhile
  if l:j >= 0
    call cursor(index(b:vt_shown, l:j) + 1, 1)
    call search('\S', 'c', line('.'))
  endif
endfunction

function! s:Every(open) abort
  let l:i = s:Here()
  for l:row in b:vt_rows
    let l:row.open = a:open && l:row.kids
  endfor
  while !a:open && l:i > 0 && b:vt_rows[l:i].depth > 0
    let l:i -= 1
  endwhile
  call s:Render(l:i)
endfunction

function! s:About() abort
  let b:vt_about = !b:vt_about
  call s:Render()
endfunction

if !exists('b:vt_rows')
  let b:vt_about = 1
  let b:vt_rows = s:Parse(getline(1, '$'))
  let b:vt_shown = []
  let s:votes = filter(range(len(b:vt_rows)), 'b:vt_rows[v:val].depth == 0')
  if len(s:votes) == 1
    call s:Open(s:votes[0], 0)
  endif
endif

setlocal buftype=nofile bufhidden=hide noswapfile nowrap cursorline nofoldenable nolist nospell nonumber norelativenumber
call s:Render(get(filter(range(len(b:vt_rows)), 'b:vt_rows[v:val].depth == 0'), 0, 0))

nnoremap <buffer> <silent> <CR> :call <SID>Toggle(0)<CR>
nnoremap <buffer> <silent> o :call <SID>Toggle(0)<CR>
nnoremap <buffer> <silent> <Space> :call <SID>Toggle(0)<CR>
nnoremap <buffer> <silent> <2-LeftMouse> :call <SID>Toggle(0)<CR>
nnoremap <buffer> <silent> s :call <SID>Toggle(1)<CR>
nnoremap <buffer> <silent> O :call <SID>Toggle(2)<CR>
nnoremap <buffer> <silent> - :call <SID>Parent()<CR>
nnoremap <buffer> <silent> E :call <SID>Every(1)<CR>
nnoremap <buffer> <silent> C :call <SID>Every(0)<CR>
nnoremap <buffer> <silent> i :call <SID>About()<CR>
nnoremap <buffer> <silent> R :call <SID>Again()<CR>
nnoremap <buffer> <silent> q :quit<CR>

if !exists('g:syntax_on')
  syntax enable
endif
syntax clear
syntax match voteHelp /^".*$/
" A row starts with its indentation, its mark and, for an action, its number: what stands next is told from
" there (`nextgroup`), which costs nothing on a long row. Looking back from every column did.
syntax match voteLead /^\%(▸\|▾\) / contains=voteMark nextgroup=voteTitle
syntax match voteLead /^ \+\%(▸ \|▾ \|  \)\%(\d\+ \)\?/ contains=voteMark nextgroup=voteChain,voteKind,voteNote,voteLabel
syntax match voteMark /▸\|▾/ contained
syntax match voteTitle /.*$/ contained contains=voteCount,voteStub
syntax match voteStub /not traced\|tracing…/ contained
syntax match voteCount /\<\d\+ reverts\?\>/ contained
syntax match voteChain /\u[A-Z0-9]*\%( [A-Z0-9]\+\)\{-}\ze  / contained
syntax match voteKind /\%(call\|scall\|dcall\|create\|event\|store\)\ze  / contained
syntax match voteNote /\%(simulated: .*\|addresses\)$/ contained
syntax match voteLabel /\%(description\|votes\|created\|executed\|check\|script\|simulated\|chains\|to create\|to execute\)\ze \{2,}/ contained
syntax match voteFunction /\.\zs[A-Za-z_][A-Za-z0-9_]*\ze(/
syntax match voteArgument /[A-Za-z_][A-Za-z0-9_]*\ze = /
syntax match voteHex /\<0x[0-9a-fA-F]\+…\?[0-9a-fA-F]*/
syntax match voteReading / (\%(×\|[0-9.]\+%\)[^()]*)/
syntax match voteReading / ([A-Za-z][A-Za-z ]*\%(([a-z ]*)\)\?)\ze[,)]/
syntax match voteGas /  [0-9_.]\+M\? gas$/
syntax match voteOk /✓ rows match the script/
syntax match voteError /✗ rows do not match the script/
syntax match voteError /=> revert.\{-}\ze\%(  [0-9_.]\+M\? gas\)\?$/

highlight default link voteHelp Comment
highlight default link voteMark NonText
highlight default link voteCount ErrorMsg
highlight default link voteStub WarningMsg
highlight default link voteTitle Title
highlight default link voteChain Statement
highlight default link voteKind Comment
highlight default link voteFunction Function
highlight default link voteArgument Identifier
highlight default link voteHex Constant
highlight default link voteReading Comment
highlight default link voteGas Comment
highlight default link voteNote Comment
highlight default link voteLabel Comment
highlight default link voteOk String
highlight default link voteError ErrorMsg
