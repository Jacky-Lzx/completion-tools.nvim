local M = {}
local CompletionItemKind = require("vim.lsp.protocol").CompletionItemKind
local directory = require("completion_tools.sources.path.directory")

function M.new(opts)
  local uv, cache, closed = vim.uv, {}, false
  local max_entries = math.floor(opts.max_entries)
  local preview = require("completion_tools.sources.path.preview").new(opts)
  local source = {
    display_name = "Path",
    score_offset = 30,
    resolve = preview.resolve,
    resolve_on_accept = false,
  }

  function source.retrigger_on_accept(entry)
    local item = entry.resolved or entry.item
    return item.data and item.data.directory == true or false
  end

  function source.complete(ctx, callback)
    -- Whitespace and quoting delimit paths; slash is required to avoid probing
    -- the filesystem for every ordinary identifier.
    local token = ctx.before:match("([^%s\"'`<>|]+)$") or ""
    local parent, name = token:match("^(.*[/\\])([^/\\]*)$")
    if not parent then
      callback({ items = {} })
      return
    end
    if parent:find("://", 1, true) then
      callback({ items = {} })
      return
    end
    local cwd = opts.get_cwd and opts.get_cwd(ctx)
      or (vim.api.nvim_buf_get_name(ctx.bufnr):match("^(.*)/") or vim.fn.getcwd())
    local expanded = parent:gsub("^~/", (vim.uv.os_homedir() or "~") .. "/")
    if expanded:sub(1, 1) ~= "/" then
      expanded = cwd .. "/" .. expanded
    end
    local start_col = ctx.col - #name
    local cancelled = false
    local function deliver(items)
      if not cancelled and not closed then
        local visible = {}
        for _, item in ipairs(items) do
          if opts.show_hidden or name:sub(1, 1) == "." or item.label:sub(1, 1) ~= "." then
            visible[#visible + 1] = item
          end
        end
        callback({ items = visible, start_col = start_col })
      end
    end
    local entry = cache[expanded]
    if entry and uv.now() - entry.time < opts.cache_ms then
      deliver(entry.items)
      return
    end
    local items = {}
    directory.read(expanded, function()
      return cancelled or closed
    end, function(file)
      local folder = file.type == "directory"
      items[#items + 1] = {
        label = file.name .. (folder and "/" or ""),
        kind = folder and CompletionItemKind.Folder or CompletionItemKind.File,
        data = { path = expanded .. file.name, directory = folder },
      }
      return #items >= max_entries
    end, function(_, opened)
      if not opened then
        deliver({})
        return
      end
      if vim.tbl_count(cache) >= 32 then
        cache = {}
      end
      cache[expanded] = { items = items, time = uv.now() }
      deliver(items)
    end)
    return function()
      cancelled = true
    end
  end
  function source.dispose()
    closed = true
    cache = {}
    preview.dispose()
  end
  return source
end

return M
