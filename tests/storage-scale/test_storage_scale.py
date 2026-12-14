"""plugins/module_utils/storage_scale.py and plugins/filter/storage_scale.py: IBM Storage
Scale's -Y listings read as the fileset role needs them. The lines are mmlsfileset and
mmlsquota output of Storage Scale 5.2.3, names changed."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tests" / "lib"))
import in_tree  # noqa: E402

storage_scale = in_tree.load("plugins/module_utils/storage_scale.py")

FILESETS = "\n".join(
    [
        "mmlsfileset::HEADER:version:reserved:reserved:filesystemName:filesetName:id:rootInode:status:path:parentId:created:inodes:dataInKB:comment:filesetMode:afmTarget:afmState:afmMode:afmFileLookupRefreshInterval:afmFileOpenRefreshInterval:afmDirLookupRefreshInterval:afmDirOpenRefreshInterval:afmAsyncDelay:afmNeedsRecovery:afmExpirationTimeout:afmRPO:afmLastPSnapId:inodeSpace:isInodeSpaceOwner:maxInodes:allocInodes:inodeSpaceMask:afmShowHomeSnapshots:afmNumReadThreads:reserved:afmReadBufferSize:afmWriteBufferSize:afmReadSparseThreshold:afmParallelReadChunkSize:afmParallelReadThreshold:snapId:afmNumFlushThreads:afmPrefetchThreshold:afmEnableAutoEviction:permChangeFlag:afmParallelWriteThreshold:freeInodes:afmNeedsResync:afmParallelWriteChunkSize:afmNumWriteThreads:afmPrimaryID:afmDRState:afmAssociatedPrimaryId:afmDIO:afmGatewayNode:afmIOFlags:afmVerifyDmapi:afmSkipHomeACL:afmSkipHomeMtimeNsec:afmForceCtimeChange:afmSkipResyncRecovery:afmSkipConflictQDrop:afmRefreshAsync:afmParallelMounts:afmRefreshOnce:afmSkipHomeCtimeNsec:afmReaddirOnce:afmResyncVer2:afmSnapUncachedRead:afmFastCreate:afmObjectXattr:afmObjectVHB:afmObjectNoDirectoryObj:afmSkipHomeRefresh:afmObjectGCS:afmObjectUserKeys:afmWriteOnClose:afmObjectSSL:afmObjectACL:afmMUPromoted:afmMUAutoRemove:afmObjFastReaddir:afmObjectBlkIO:preventSnapshotRestore:permInheritFlag:afmIOFlags2:afmRemoteUpdate:afmDisableReaddirOpt:afmObjectFastReaddir2:afmObjDisableLargeAttr:afmRecoveryVer2:afmFailoverMap:afmSyncReadMount:afmObjectBlkIO:afmObjectLazyMigrate:afmObjectAZ:afmObjectPreferDir:afmEvictRange:falStatus:",
        "mmlsfileset::0:1:::fs1:root:0:3:Linked:%2Fgpfs%2Ffs1:--:Mon Jan  6 10%3A00%3A00 2025:-:-:root fileset:off:-:-:-:-:-:-:-:-:-:-:-:-:0:1:5551116288:845742080:0:-:-:-:-:-:-:-:-:0:-:-:-:chmodAndSetacl:-:186654187:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:no:inheritAclOnly:-:-:-:-:-:-:-:-:-:-:-:-:-:default:",
        "mmlsfileset::0:1:::fs1:apps:1:524291:Linked:%2Fgpfs%2Ffs1%2Fapps:0:Mon Jan  6 10%3A00%3A00 2025:-:-:shared software:off:-:-:-:-:-:-:-:-:-:-:-:-:1:1:10000000:100352:0:-:-:-:-:-:-:-:-:0:-:-:-:chmodAndSetacl:-:186654187:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:no:inheritAclOnly:-:-:-:-:-:-:-:-:-:-:-:-:-:default:",
        "mmlsfileset::0:1:::fs1:scratch:2::Unlinked:--:--:Mon Jan  6 10%3A00%3A00 2025:-:-::off:-:-:-:-:-:-:-:-:-:-:-:-:0:0:0:0:0:-:-:-:-:-:-:-:-:0:-:-:-:chmodAndSetacl:-:186654187:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:-:no:inheritAclOnly:-:-:-:-:-:-:-:-:-:-:-:-:-:default:",
    ]
)
QUOTA = "\n".join(
    [
        "mmlsquota:fileset:HEADER:version:reserved:reserved:filesystemName:quotaType:id:name:blockUsage:blockQuota:blockLimit:blockInDoubt:blockGrace:filesUsage:filesQuota:filesLimit:filesInDoubt:filesGrace:remarks:fid:filesetname:",
        "mmlsquota:fileset:0:1:::fs1:FILESET:1:apps:140000000:1048576000:1073741824:110078208:none:1000000:0:0:6584:none::::",
    ]
)


class Filesets(unittest.TestCase):
    def test_each_fileset_by_name(self):
        got = storage_scale.filesets(FILESETS)
        self.assertEqual(sorted(got), ["apps", "root", "scratch"])
        self.assertEqual(
            got["apps"],
            {
                "status": "Linked",
                "path": "/gpfs/fs1/apps",
                "inode_space": 1,
                "inode_space_owner": True,
                "max_inodes": 10000000,
                "alloc_inodes": 100352,
                "comment": "shared software",
            },
        )

    def test_an_unlinked_fileset_has_no_path(self):
        got = storage_scale.filesets(FILESETS)["scratch"]
        self.assertEqual((got["status"], got["path"], got["inode_space_owner"]), ("Unlinked", "", False))

    def test_a_record_before_its_header_is_refused(self):
        with self.assertRaises(ValueError):
            storage_scale.filesets(FILESETS.split("\n", 1)[1])


class FilesetQuota(unittest.TestCase):
    def test_limits_in_bytes(self):
        self.assertEqual(
            storage_scale.fileset_quota(QUOTA),
            {"block_soft": 1048576000 * 1024, "block_hard": 1073741824 * 1024},
        )

    def test_no_fileset_record_is_refused(self):
        with self.assertRaises(ValueError):
            storage_scale.fileset_quota(QUOTA.split("\n")[0])


if __name__ == "__main__":
    unittest.main()
