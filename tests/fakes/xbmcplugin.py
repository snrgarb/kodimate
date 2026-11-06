# Recorded per handle: {'items': [(url, listitem, isFolder)], 'content':,
# 'end': {'succeeded':, 'cacheToDisc':}}.
directories = {}


def _dir(handle):
    return directories.setdefault(handle, {'items': [], 'content': None, 'end': None})


def addDirectoryItem(handle, url, listitem, isFolder=False, totalItems=0):
    _dir(handle)['items'].append((url, listitem, isFolder))
    return True


def addDirectoryItems(handle, items, totalItems=0):
    _dir(handle)['items'].extend(items)
    return True


def setContent(handle, content):
    _dir(handle)['content'] = content


def endOfDirectory(handle, succeeded=True, updateListing=False, cacheToDisc=True):
    _dir(handle)['end'] = {'succeeded': succeeded, 'cacheToDisc': cacheToDisc}
