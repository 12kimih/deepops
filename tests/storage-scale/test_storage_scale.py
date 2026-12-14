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


MMLSFS = "\n".join(
    [
        "mmlsfs::HEADER:version:reserved:reserved:deviceName:fieldName:data:remarks:",
        "mmlsfs::0:1:::fs1:quotasEnforced:user;group;fileset::",
        "mmlsfs::0:1:::fs1:blockSize:16777216::",
        "mmlsfs::0:1:::fs1:perfilesetQuotas:no::",
        "mmlsfs::0:1:::fs1:defaultMountPoint:%2Fgpfs%2Ffs1::",
    ]
)
REPQUOTA_HEAD = (
    "mmrepquota::HEADER:version:reserved:reserved:filesystemName:quotaType:id:name:blockUsage:blockQuota:"
    "blockLimit:blockInDoubt:blockGrace:filesUsage:filesQuota:filesLimit:filesInDoubt:filesGrace:remarks:"
    "quota:defQuota:fid:filesetname:"
)
REPQUOTA = "\n".join(
    [
        REPQUOTA_HEAD,
        "mmrepquota::0:1:::fs1:USR:0:0:427191792:0:0:655312:none:727275:0:0:38:none:default on:on:on:::",
        "mmrepquota::0:1:::fs1:USR:1001:1001:50779888:0:42949672960:0:none:36827:0:0:0:none:e:on:on:::",
        "mmrepquota::0:1:::fs1:USR:1002:1002:-64:0:0:0:none:3:0:0:0:none:d_fsys:on:on:::",
        "mmrepquota::0:1:::fs1:GRP:100:100:5:0:0:0:none:3:0:0:0:none:i:on:on:::",
    ]
)


class FilesystemAttributes(unittest.TestCase):
    def test_each_attribute_by_its_field_name(self):
        self.assertEqual(
            storage_scale.filesystem_attributes(MMLSFS),
            {"quotasEnforced": "user;group;fileset", "blockSize": "16777216", "perfilesetQuotas": "no",
             "defaultMountPoint": "/gpfs/fs1"},
        )  # fmt: skip


class UserQuotas(unittest.TestCase):
    def test_the_user_records_by_name_in_kib(self):
        got = storage_scale.user_quotas(REPQUOTA)
        self.assertEqual(sorted(got), ["0", "1001", "1002"], "users alone, no group record")
        self.assertEqual(
            got["1001"],
            {"blockUsage": 50779888, "blockQuota": 0, "blockLimit": 42949672960, "filesUsage": 36827,
             "filesQuota": 0, "filesLimit": 0, "remarks": "e"},
        )  # fmt: skip
        self.assertEqual(got["1002"]["blockUsage"], -64, "as printed: the reader decides")

    def test_a_record_without_a_figure_is_refused(self):
        with self.assertRaisesRegex(ValueError, "blockLimit"):
            storage_scale.user_quotas(REPQUOTA.replace("blockLimit:", "", 1))


if __name__ == "__main__":
    unittest.main()
