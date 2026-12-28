package eda.meter;
import eda.Meter;
import net.minecraft.core.BlockPos;
import net.minecraft.world.level.chunk.LevelChunk;
import net.minecraft.world.level.block.state.BlockState;
import org.spongepowered.asm.mixin.Mixin;
import org.spongepowered.asm.mixin.injection.*;
import org.spongepowered.asm.mixin.injection.callback.CallbackInfoReturnable;

@Mixin(LevelChunk.class)
public abstract class CountChanges {
    @Inject(method="setBlockState",at=@At("RETURN"))
    private void sample(BlockPos p, BlockState next, int flags, CallbackInfoReturnable<BlockState> ret) {
        if(ret.getReturnValue()!=null && ret.getReturnValue()!=next)
            Meter.changed(((LevelChunk)(Object)this).getLevel(),p,next);
    }
}
